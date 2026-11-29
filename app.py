import hashlib
import hmac
import logging
import os
import time
import unicodedata
from collections import OrderedDict

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request

# Carga variables desde .env en entorno local (en Render se usan Environment Variables)
load_dotenv()

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("chatbot_ig")

app = Flask(__name__)

# Credenciales y configuración desde variables de entorno
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "").strip()
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "").strip()
IG_ACCOUNT_ID = os.environ.get("IG_ACCOUNT_ID", "").strip()
APP_SECRET = os.environ.get("APP_SECRET", "").strip()  # Opcional: valida firma X-Hub-Signature-256
GRAPH_API_VERSION = os.environ.get("GRAPH_API_VERSION", "v21.0").strip()
GRAPH_API_BASE_URL = os.environ.get("GRAPH_API_BASE_URL", "").strip()
COOLDOWN_SECONDS = int(os.environ.get("COOLDOWN_SECONDS", "60"))

MAX_PROCESSED_IDS = 1000
REQUEST_TIMEOUT_SECONDS = 10

# Cachés en memoria para evitar respuestas duplicadas y spam
processed_message_ids: OrderedDict[str, float] = OrderedDict()
last_reply_by_sender: dict[str, float] = {}

PALABRAS_CURSO = (
    "curso",
    "cursos",
    "precio",
    "costo",
    "informacion",
    "info",
    "inscripcion",
    "inscribo",
    "pago",
    "clase",
    "clases",
    "farmaco",
    "anatomia",
    "anatomy",
    "easy anatomy",
    "blue sky",
    "implantes",
)

RESPUESTA_CURSOS = (
    "¡Hola! Gracias por escribirnos. Aquí tienes toda la información, "
    "temarios e inscripción de nuestros cursos disponibles: "
    "https://drcarlospetit.com"
)


def validar_configuracion_inicial() -> None:
    faltantes = [
        nombre
        for nombre, valor in (
            ("VERIFY_TOKEN", VERIFY_TOKEN),
            ("ACCESS_TOKEN", ACCESS_TOKEN),
            ("IG_ACCOUNT_ID", IG_ACCOUNT_ID),
        )
        if not valor
    ]
    if faltantes:
        logger.warning(
            "Variables de entorno faltantes: %s. Configúralas en .env (local) o en Render.",
            ", ".join(faltantes),
        )
    else:
        logger.info("Configuración de entorno cargada correctamente.")


def normalizar_texto(texto: str) -> str:
    """Convierte a minúsculas y elimina tildes/diacríticos para facilitar la coincidencia."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn"
    )
    return sin_tildes.lower().strip()


def verificar_firma_meta(raw_body: bytes, signature_header: str | None) -> bool:
    """Valida X-Hub-Signature-256 si APP_SECRET está configurado."""
    if not APP_SECRET:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    firma_recibida = signature_header.split("=", 1)[1]
    firma_esperada = hmac.new(
        APP_SECRET.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(firma_recibida, firma_esperada)


def es_mensaje_duplicado(message_id: str | None) -> bool:
    """Evita procesar el mismo mid dos veces ante reintentos del webhook de Meta."""
    if not message_id:
        return False
    if message_id in processed_message_ids:
        return True
    processed_message_ids[message_id] = time.time()
    if len(processed_message_ids) > MAX_PROCESSED_IDS:
        processed_message_ids.popitem(last=False)
    return False


def esta_en_cooldown(sender_id: str) -> bool:
    """Evita enviar múltiples respuestas idénticas seguidas al mismo usuario."""
    if COOLDOWN_SECONDS <= 0:
        return False
    ultimo_envio = last_reply_by_sender.get(sender_id)
    if ultimo_envio and (time.time() - ultimo_envio) < COOLDOWN_SECONDS:
        return True
    return False


def registrar_envio(sender_id: str) -> None:
    ahora = time.time()
    last_reply_by_sender[sender_id] = ahora
    # Limpieza básica para evitar crecimiento indefinido en memoria
    if len(last_reply_by_sender) > MAX_PROCESSED_IDS:
        expirados = [
            uid
            for uid, ts in last_reply_by_sender.items()
            if (ahora - ts) >= max(COOLDOWN_SECONDS, 60)
        ]
        for uid in expirados:
            last_reply_by_sender.pop(uid, None)


def obtener_base_url_graph() -> str:
    """Usa graph.instagram.com para tokens IGAA... y graph.facebook.com para tokens EAA..."""
    if GRAPH_API_BASE_URL:
        return GRAPH_API_BASE_URL.rstrip("/")
    if ACCESS_TOKEN.startswith("IG"):
        return "https://graph.instagram.com"
    return "https://graph.facebook.com"


def enviar_mensaje(recipient_id: str, texto: str) -> bool:
    if not ACCESS_TOKEN or not IG_ACCOUNT_ID:
        logger.error("No se puede enviar DM: faltan ACCESS_TOKEN o IG_ACCOUNT_ID.")
        return False

    base_url = obtener_base_url_graph()
    url = f"{base_url}/{GRAPH_API_VERSION}/{IG_ACCOUNT_ID}/messages"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "recipient": {"id": recipient_id},
        "message": {"text": texto},
    }

    try:
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if 200 <= response.status_code < 300:
            logger.info("DM enviado correctamente a %s (HTTP %s).", recipient_id, response.status_code)
            return True

        logger.error(
            "Error de la API de Instagram al responder a %s (HTTP %s): %s",
            recipient_id,
            response.status_code,
            response.text,
        )
        return False
    except requests.exceptions.Timeout:
        logger.error("Timeout al intentar enviar DM a %s.", recipient_id)
        return False
    except requests.exceptions.RequestException as exc:
        logger.exception("Error de red al enviar DM a %s: %s", recipient_id, exc)
        return False


def procesar_evento_mensaje(messaging_event: dict) -> None:
    message = messaging_event.get("message")
    if not message:
        return

    # Prevención de bucles: ignorar ecos, mensajes borrados o no soportados
    if message.get("is_echo") or message.get("is_deleted") or message.get("is_unsupported"):
        logger.debug("Evento ignorado (echo/deleted/unsupported).")
        return

    sender_id = str(messaging_event.get("sender", {}).get("id", "")).strip()
    if not sender_id:
        logger.warning("Evento sin sender.id: %s", messaging_event)
        return

    # Doble protección contra bucles propios
    if IG_ACCOUNT_ID and sender_id == IG_ACCOUNT_ID:
        logger.debug("Mensaje propio ignorado (sender_id == IG_ACCOUNT_ID).")
        return

    message_id = message.get("mid")
    if es_mensaje_duplicado(message_id):
        logger.info("Mensaje duplicado ignorado (mid=%s).", message_id)
        return

    texto_original = message.get("text")
    if not texto_original:
        logger.debug("Mensaje sin texto (posible adjunto/reacción) de %s.", sender_id)
        return

    texto_normalizado = normalizar_texto(texto_original)
    logger.info("DM recibido de %s (mid=%s): %r", sender_id, message_id, texto_original)

    if any(palabra in texto_normalizado for palabra in PALABRAS_CURSO):
        if esta_en_cooldown(sender_id):
            logger.info(
                "Cooldown activo (%ss) para %s; se omite respuesta repetida.",
                COOLDOWN_SECONDS,
                sender_id,
            )
            return

        if enviar_mensaje(sender_id, RESPUESTA_CURSOS):
            registrar_envio(sender_id)


@app.route("/", methods=["GET"])
@app.route("/health", methods=["GET"])
def health_check():
    return jsonify({"status": "ok", "service": "chatbot-ig-drcarlospetit"}), 200


@app.route("/webhook", methods=["GET"])
def verificar_webhook():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token", "")
    challenge = request.args.get("hub.challenge")

    if not VERIFY_TOKEN:
        logger.error("VERIFY_TOKEN no está configurado en el servidor.")
        return "VERIFY_TOKEN no configurado", 500

    if mode == "subscribe" and hmac.compare_digest(token, VERIFY_TOKEN):
        logger.info("Webhook verificado correctamente por Meta.")
        return challenge or "", 200

    logger.warning("Intento fallido de verificación de webhook (mode=%s).", mode)
    return "Error de verificación", 403


@app.route("/webhook", methods=["POST"])
def recibir_eventos():
    if not verificar_firma_meta(request.get_data(), request.headers.get("X-Hub-Signature-256")):
        logger.warning("Firma X-Hub-Signature-256 inválida. Solicitud rechazada.")
        return "Firma inválida", 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        logger.warning("Payload POST inválido o vacío en /webhook.")
        return "Payload inválido", 400

    if data.get("object") != "instagram":
        logger.debug("Objeto ignorado: %s", data.get("object"))
        return "EVENT_IGNORED", 200

    for entry in data.get("entry", []):
        for messaging_event in entry.get("messaging", []):
            try:
                procesar_evento_mensaje(messaging_event)
            except Exception as exc:
                logger.exception("Error inesperado procesando evento: %s", exc)

    return "EVENT_RECEIVED", 200


validar_configuracion_inicial()

if __name__ == "__main__":
    puerto = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=puerto, debug=False)
