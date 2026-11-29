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
WELCOME_COOLDOWN_SECONDS = int(os.environ.get("WELCOME_COOLDOWN_SECONDS", "86400"))  # 24 h
HANDOFF_PAUSE_SECONDS = int(os.environ.get("HANDOFF_PAUSE_SECONDS", "86400"))  # 24 h

MAX_PROCESSED_IDS = 1000
REQUEST_TIMEOUT_SECONDS = 10

# Cachés en memoria para evitar duplicados, spam e interrupciones a respuestas manuales
processed_message_ids: OrderedDict[str, float] = OrderedDict()
last_reply_by_sender_cat: dict[tuple[str, str], float] = {}
human_handoff_until: dict[str, float] = {}
bot_sent_message_ids: OrderedDict[str, float] = OrderedDict()

PALABRAS_ANATOMY = (
    "easy anatomy",
    "anatomia",
    "anatomy",
    "inscribo",
    "nscribo",
    "metodos de pago",
    "metodo de pago",
    "pago",
    "registro",
    "registrar",
    "material de apoyo",
    "material",
)

MENSAJES_ANATOMY = (
    (
        "En EASY ANATOMY veremos en 3D todo lo que necesitas para aprender Anatomía:\n\n"
        "✅ N. Trigémino: Bloqueos anestésicos sin fallas.\n"
        "✅ N. Facial: Zonas de peligro para operar seguro.\n"
        "✅ Carótida Externa y Músculos: Control de hemorragias, infecciones y colgajos.\n\n"
        "🗓️ 3 Clases en Vivo por Zoom: 2, 9 y 16 de Diciembre (8:00 PM VET).\n"
        "🎥 Material de estudio + 20 días de grabaciones en HD en tu aula virtual.\n"
        "🔥 $29 USD (o en Bs. a tasa BCV).\n\n"
        "Para Inscripciones y más información toca la siguiente imagen:"
    ),
    "https://drcarlospetit.com/anatomy",
)

PALABRAS_FARMACO = (
    "farmaco facil",
    "farmaco",
    "farmacologia",
)

MENSAJES_FARMACO = (
    (
        "Con gusto le compartimos la información del curso Fármaco Fácil.\n\n"
        "Puede consultar el temario completo, detalles e inscripción directamente en nuestra plataforma oficial:\n"
        "https://drcarlospetit.com/farmacofacil"
    ),
)

PALABRAS_HUMANO = (
    "hablar con el doctor",
    "hablar con el dr",
    "hablar con carlos",
    "comunicarme con el doctor",
    "comunicarme con el dr",
    "consulta personal",
    "whatsapp",
    "asesor",
    "humano",
)

MENSAJES_HUMANO = (
    (
        "Con gusto. Para comunicarse directamente con el Dr. Carlos Petit, "
        "por favor envíe un mensaje de WhatsApp al +1 321 900 5570 o toque el siguiente enlace:\n\n"
        "https://wa.me/13219005570"
    ),
)

PALABRAS_CURSO_GENERAL = (
    "curso",
    "cursos",
    "precio",
    "costo",
    "informacion",
    "info",
    "inscripcion",
    "clase",
    "clases",
    "blue sky",
    "implantes",
)

MENSAJES_CURSO_GENERAL = (
    (
        "Hola, gracias por escribirnos. Aquí puede consultar toda la información, "
        "temarios e inscripción de nuestros cursos disponibles:\n"
        "https://drcarlospetit.com"
    ),
)

MENSAJES_BIENVENIDA = (
    (
        "Hola, gracias por contactar al equipo académico del Dr. Carlos Petit.\n\n"
        "Para brindarle una atención inmediata, por favor responda con el número de la opción de su interés:\n\n"
        "1️⃣ Curso EASY ANATOMY 3D (temario, fechas e inscripción)\n"
        "2️⃣ Curso Fármaco Fácil (información e inscripción)\n"
        "3️⃣ Comunicarse directamente con el Dr. Carlos Petit"
    ),
)

PAUSA_ENTRE_MENSAJES_SEGUNDOS = 1.0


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


def esta_en_cooldown(sender_id: str, categoria: str) -> bool:
    """Evita repetir la misma categoría de respuesta (60 s normal, 24 h para bienvenida)."""
    ventana = WELCOME_COOLDOWN_SECONDS if categoria == "bienvenida" else COOLDOWN_SECONDS
    if ventana <= 0:
        return False
    ultimo_envio = last_reply_by_sender_cat.get((sender_id, categoria))
    if ultimo_envio and (time.time() - ultimo_envio) < ventana:
        return True
    return False


def registrar_envio(sender_id: str, categoria: str) -> None:
    ahora = time.time()
    last_reply_by_sender_cat[(sender_id, categoria)] = ahora
    if len(last_reply_by_sender_cat) > MAX_PROCESSED_IDS:
        expirados = [
            clave
            for clave, ts in last_reply_by_sender_cat.items()
            if (ahora - ts) >= max(WELCOME_COOLDOWN_SECONDS, COOLDOWN_SECONDS, 60)
        ]
        for clave in expirados:
            last_reply_by_sender_cat.pop(clave, None)


def activar_human_handoff(user_id: str) -> None:
    """Pausa el bot para este usuario durante HANDOFF_PAUSE_SECONDS (por defecto 24 h)."""
    ahora = time.time()
    human_handoff_until[user_id] = ahora + HANDOFF_PAUSE_SECONDS
    if len(human_handoff_until) > MAX_PROCESSED_IDS:
        expirados = [uid for uid, hasta in human_handoff_until.items() if hasta <= ahora]
        for uid in expirados:
            human_handoff_until.pop(uid, None)


def esta_en_human_handoff(user_id: str) -> bool:
    hasta = human_handoff_until.get(user_id)
    if not hasta:
        return False
    if time.time() < hasta:
        return True
    human_handoff_until.pop(user_id, None)
    return False


def registrar_mid_bot(message_id: str | None) -> None:
    if not message_id:
        return
    bot_sent_message_ids[message_id] = time.time()
    if len(bot_sent_message_ids) > MAX_PROCESSED_IDS:
        bot_sent_message_ids.popitem(last=False)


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
            try:
                resp_json = response.json()
                registrar_mid_bot(resp_json.get("message_id"))
            except ValueError:
                pass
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


def proviene_de_anuncio(messaging_event: dict) -> bool:
    """Detecta si el DM llegó desde un anuncio pago de Instagram (Click-to-Instagram-DM)."""
    posibles_referrals = [
        messaging_event.get("referral"),
        (messaging_event.get("message") or {}).get("referral"),
        (messaging_event.get("postback") or {}).get("referral"),
    ]
    for ref in posibles_referrals:
        if not isinstance(ref, dict):
            continue
        source = str(ref.get("source", "")).upper()
        if source == "ADS" or ref.get("ad_id") or ref.get("ads_context_data"):
            return True
    return False


def enviar_secuencia(recipient_id: str, mensajes: tuple[str, ...]) -> bool:
    """Envía uno o varios mensajes en orden, con breve pausa para conservar la secuencia."""
    al_menos_uno_enviado = False
    for indice, texto in enumerate(mensajes):
        if indice > 0 and PAUSA_ENTRE_MENSAJES_SEGUNDOS > 0:
            time.sleep(PAUSA_ENTRE_MENSAJES_SEGUNDOS)
        if enviar_mensaje(recipient_id, texto):
            al_menos_uno_enviado = True
        else:
            break
    return al_menos_uno_enviado


def seleccionar_respuesta(texto_normalizado: str, es_anuncio: bool) -> tuple[str, tuple[str, ...]]:
    """Devuelve (categoria, mensajes) según prioridad:
    1) Anuncio / opción 1 / Easy Anatomy
    2) Opción 2 / Fármaco Fácil
    3) Opción 3 / Hablar con el Dr. Carlos Petit (Human Handoff)
    4) Palabras generales de cursos
    5) Bienvenida con menú profesional (cualquier otro DM)
    """
    if (
        es_anuncio
        or texto_normalizado in ("1", "1️⃣", "opcion 1")
        or any(palabra in texto_normalizado for palabra in PALABRAS_ANATOMY)
    ):
        return ("easy_anatomy", MENSAJES_ANATOMY)

    if texto_normalizado in ("2", "2️⃣", "opcion 2") or any(
        palabra in texto_normalizado for palabra in PALABRAS_FARMACO
    ):
        return ("farmaco_facil", MENSAJES_FARMACO)

    if texto_normalizado in ("3", "3️⃣", "opcion 3") or any(
        palabra in texto_normalizado for palabra in PALABRAS_HUMANO
    ):
        return ("human_handoff", MENSAJES_HUMANO)

    if any(palabra in texto_normalizado for palabra in PALABRAS_CURSO_GENERAL):
        return ("cursos_general", MENSAJES_CURSO_GENERAL)

    return ("bienvenida", MENSAJES_BIENVENIDA)


def procesar_evento_mensaje(messaging_event: dict) -> None:
    message = messaging_event.get("message")
    postback = messaging_event.get("postback")
    es_anuncio = proviene_de_anuncio(messaging_event)

    if not message and not postback and not es_anuncio:
        return

    # Si es un eco: si NO lo envió este bot, significa que el doctor respondió manualmente -> pausar bot 24 h
    if message and message.get("is_echo"):
        echo_mid = message.get("mid")
        recipient_id = str(messaging_event.get("recipient", {}).get("id", "")).strip()
        if recipient_id and echo_mid not in bot_sent_message_ids:
            activar_human_handoff(recipient_id)
            logger.info(
                "Respuesta manual detectada hacia %s; bot pausado por %ss.",
                recipient_id,
                HANDOFF_PAUSE_SECONDS,
            )
        return

    if message and (message.get("is_deleted") or message.get("is_unsupported")):
        logger.debug("Evento ignorado (deleted/unsupported).")
        return

    sender_id = str(messaging_event.get("sender", {}).get("id", "")).strip()
    if not sender_id:
        logger.warning("Evento sin sender.id: %s", messaging_event)
        return

    # Doble protección contra bucles propios
    if IG_ACCOUNT_ID and sender_id == IG_ACCOUNT_ID:
        logger.debug("Mensaje propio ignorado (sender_id == IG_ACCOUNT_ID).")
        return

    if message:
        event_id = message.get("mid")
        texto_original = message.get("text", "")
    elif postback:
        event_id = postback.get("mid") or f"postback:{sender_id}:{messaging_event.get('timestamp')}"
        texto_original = postback.get("title") or postback.get("payload") or ""
    else:
        event_id = f"referral:{sender_id}:{messaging_event.get('timestamp')}"
        texto_original = ""

    if es_mensaje_duplicado(event_id):
        logger.info("Evento duplicado ignorado (id=%s).", event_id)
        return

    if not texto_original and not es_anuncio:
        logger.debug("Mensaje sin texto (posible adjunto/reacción) de %s.", sender_id)
        return

    if esta_en_human_handoff(sender_id):
        logger.info("Human handoff activo para %s; el bot no interrumpe.", sender_id)
        return

    texto_normalizado = normalizar_texto(texto_original)
    logger.info(
        "DM recibido de %s (id=%s, ad=%s): %r",
        sender_id,
        event_id,
        es_anuncio,
        texto_original,
    )

    categoria, mensajes = seleccionar_respuesta(texto_normalizado, es_anuncio)

    if esta_en_cooldown(sender_id, categoria):
        logger.info(
            "Cooldown activo para %s (categoria=%s); se omite respuesta repetida.",
            sender_id,
            categoria,
        )
        return

    logger.info("Enviando secuencia '%s' (%d mensajes) a %s.", categoria, len(mensajes), sender_id)
    if enviar_secuencia(sender_id, mensajes):
        registrar_envio(sender_id, categoria)
        if categoria == "human_handoff":
            activar_human_handoff(sender_id)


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

    logger.info("Webhook POST recibido: %s", data)

    if data.get("object") != "instagram":
        logger.info("Objeto ignorado: %s", data.get("object"))
        return "EVENT_IGNORED", 200

    for entry in data.get("entry", []):
        for messaging_event in entry.get("messaging", []):
            try:
                procesar_evento_mensaje(messaging_event)
            except Exception as exc:
                logger.exception("Error inesperado procesando evento messaging: %s", exc)

        for change in entry.get("changes", []):
            if change.get("field") in ("messages", "messaging_postbacks", "messaging_referral"):
                valor = change.get("value")
                if isinstance(valor, dict):
                    try:
                        procesar_evento_mensaje(valor)
                    except Exception as exc:
                        logger.exception("Error inesperado procesando evento changes: %s", exc)

    return "EVENT_RECEIVED", 200


validar_configuracion_inicial()

if __name__ == "__main__":
    puerto = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=puerto, debug=False)
