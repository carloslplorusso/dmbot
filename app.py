import hashlib
import hmac
import logging
import os
import time
import unicodedata
from collections import OrderedDict
from typing import Any

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request

try:
    from google import genai
except ImportError:  # pragma: no cover - fallback si no está instalado
    genai = None

# Carga variables desde .env en entorno local (en Render se usan Environment Variables)
load_dotenv()

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("chatbot_ig")

app = Flask(__name__)

# ==============================================================================
# 1. CONFIGURACIÓN Y VARIABLES DE ENTORNO
# ==============================================================================
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "").strip()
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "").strip()
IG_ACCOUNT_ID = os.environ.get("IG_ACCOUNT_ID", "").strip()
APP_SECRET = os.environ.get("APP_SECRET", "").strip()  # Opcional: valida X-Hub-Signature-256
GRAPH_API_VERSION = os.environ.get("GRAPH_API_VERSION", "v21.0").strip()
GRAPH_API_BASE_URL = os.environ.get("GRAPH_API_BASE_URL", "").strip()

# Motor de IA (Google Gemini API - modelo actual gemini-4-hydrogen)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip()

# Ventanas y límites operativos
SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_SECONDS", "86400"))  # 24 h (ventana Meta)
COOLDOWN_SECONDS = int(os.environ.get("COOLDOWN_SECONDS", "15"))
PAUSA_ENTRE_MENSAJES_SEGUNDOS = float(os.environ.get("PAUSA_ENTRE_MENSAJES_SEGUNDOS", "0.8"))
MAX_HISTORY_MESSAGES = 6
MAX_PROCESSED_IDS = 1500
MAX_IG_MESSAGE_CHARS = 980  # Margen seguro bajo el límite oficial de 1000 caracteres de IG
REQUEST_TIMEOUT_SECONDS = 10

WHATSAPP_NUMERO = "+1 321-900-5570"
WHATSAPP_URL = "https://wa.me/13219005570"

# ==============================================================================
# 2. ESTADOS DE LA MÁQUINA CONVERSACIONAL Y MEMORIA EN SESIÓN (TTL 24 H)
# ==============================================================================
ESTADO_INICIO = "INICIO"
ESTADO_EXPLORANDO = "EXPLORANDO_OPCIONES"
ESTADO_DETALLE_CURSO = "DETALLE_CURSO"
ESTADO_DERIVADO_WHATSAPP = "DERIVADO_WHATSAPP"
ESTADO_ESPERANDO_FOLLOW = "ESPERANDO_FOLLOW_RECURSO"

sessions: dict[str, dict[str, Any]] = {}
processed_event_ids: OrderedDict[str, float] = OrderedDict()
bot_sent_message_ids: OrderedDict[str, float] = OrderedDict()
last_reply_by_sender_cat: dict[tuple[str, str], float] = {}

# Cliente Gemini lazy-loaded
_gemini_client = None


def obtener_cliente_gemini():
    global _gemini_client
    if not GEMINI_API_KEY or genai is None:
        return None
    if _gemini_client is None:
        try:
            _gemini_client = genai.Client(api_key=GEMINI_API_KEY)
        except Exception as exc:
            logger.error("No se pudo inicializar el cliente de Gemini: %s", exc)
            return None
    return _gemini_client


# ==============================================================================
# 3. BASE DE CONOCIMIENTO, MENSAJES CONCRETOS Y CAMPAÑAS COMMENT-TO-DM
# ==============================================================================
MENSAJE_BIENVENIDA_MENU = (
    "¡Hola! Qué gusto saludarte por aquí 🙌 Soy el asistente del Dr. Carlos Petit "
    "(Odontólogo y Cirujano Bucomaxilofacial).\n\n"
    "Cuéntame con tus propias palabras en qué te puedo ayudar, o elige el número de la opción que te interese:\n\n"
    "1️⃣ Curso EASY ANATOMY 3D (anatomía aplicada de cabeza y cuello en 3D)\n"
    "2️⃣ Curso Fármaco Fácil (antibióticos y analgésicos en odontología)\n"
    "3️⃣ INBDE Pro / INBDE Pro Lab (preparación para odontólogos internacionales)\n"
    "4️⃣ Hablar directamente con el Dr. Carlos Petit (atención personalizada)"
)

MENSAJES_EASY_ANATOMY = (
    (
        "¡Excelente elección! En EASY ANATOMY 3D vemos en 3D todo lo que necesitas para dominar "
        "la anatomía clínica aplicada de cabeza y cuello con seguridad:\n\n"
        "✅ N. Trigémino: bloqueos anestésicos sin fallas.\n"
        "✅ N. Facial: zonas de peligro para operar seguro.\n"
        "✅ Carótida Externa y Músculos: control de hemorragias, infecciones y colgajos.\n\n"
        "🗓️ Modalidad: 3 clases en vivo por Zoom (8:00 PM VET).\n"
        "🎥 Incluye material de estudio + 20 días de grabaciones en HD en tu aula virtual.\n"
        "🔥 Inversión: $29 USD (o en Bs. a tasa BCV).\n\n"
        "Para inscribirte y ver el temario completo, toca la siguiente imagen. "
        "¿Te gustaría formalizar tu cupo o tienes alguna duda puntual sobre el curso?"
    ),
    "https://drcarlospetit.com/anatomy",
)

MENSAJES_FARMACO_FACIL = (
    (
        "¡Fármaco Fácil es uno de los cursos más prácticos para el día a día clínico! 💊\n\n"
        "Está enfocado en la prescripción segura y basada en evidencia de antibióticos y analgésicos "
        "en odontología, para que sepas exactamente qué indicar, en qué dosis y en qué paciente sin dudas.\n\n"
        "💻 Modalidad: 100% online con acceso a las grabaciones y material de apoyo.\n"
        "📝 Cómo inscribirte: entra al enlace de abajo, revisa el temario y elige tu método de pago para activar tu acceso.\n\n"
        "¿Quieres que te ayude con algún detalle de la inscripción o prefieres hablar directo por WhatsApp?"
    ),
    "https://drcarlospetit.com/farmacofacil",
)

MENSAJES_INBDE_PRO = (
    (
        "¡Qué meta tan importante! En INBDE Pro / INBDE Pro Lab acompañamos a odontólogos internacionales "
        "en su preparación para aprobar el INBDE con un método estructurado y realista 🌎🦷\n\n"
        "✅ Clases de preparación en vivo enfocadas en razonamiento clínico y casos tipo examen.\n"
        "✅ Acceso a la plataforma de práctica interactiva en INBDE Pro Lab para entrenar con preguntas actualizadas.\n\n"
        "Para empezar, puedes explorar el programa y la plataforma aquí:\n"
        "https://inbdeprolab.com\n\n"
        "¿En qué etapa de tu proceso hacia el INBDE te encuentras? Si quieres orientación directa, "
        "escribe 4 y te paso el WhatsApp personal del Dr. Carlos Petit."
    ),
)

MENSAJE_CIERRE_WHATSAPP = (
    "Para atenderte personalmente y resolver esto rápido, escríbeme directo a mi WhatsApp personal: "
    f"{WHATSAPP_NUMERO} (o toca aquí: {WHATSAPP_URL}).\n\n"
    "¡Por allá te respondo yo mismo! Si en otro momento quieres volver a ver el menú de cursos, "
    "solo escríbeme la palabra \"menú\"."
)

# Campañas Comment-to-DM listas para activar cuando tengas tu post/reel y mensaje.
# Ver documentación completa en PLAN_COMMENT_TO_DM.md
CAMPANAS_COMENTARIOS: list[dict[str, Any]] = [
    # {
    #     "id": "ejemplo_guia",
    #     "activa": False,
    #     "media_id": None,  # None = cualquier post/reel, o el media_id específico
    #     "palabras_clave": ("guia", "pdf", "quiero"),
    #     "modo_doble_paso": False,
    #     "dm_inicial": (
    #         "¡Hola! Gracias por comentar en el post 🙌\n\n"
    #         "Aquí tienes el acceso directo al contenido prometido:\n"
    #         "https://drcarlospetit.com\n\n"
    #         "Si aún no me sigues en @drcarlospetit, toca Seguir para no perderte las próximas clases y guías gratuitas."
    #     ),
    #     "dm_entrega_paso_2": "",
    #     "respuesta_publica": "¡Listo! Te lo acabo de enviar por DM 📩 Revisa tu bandeja de mensajes.",
    # }
]

SYSTEM_INSTRUCTION_GEMINI = f"""Eres el asistente conversacional oficial en Instagram DM del Dr. Carlos Petit (Odontólogo y Cirujano Bucomaxilofacial, cuenta @drcarlospetit).

IDENTIDAD Y TONO:
- Eres cálido, empático, elocuente, cercano, humano y académicamente sólido.
- Jamás suenes robótico, frío ni corporativo ("nuestro departamento se comunicará con usted" está PROHIBIDO).
- Valida siempre primero lo que dijo o sintió el usuario (por ejemplo, si respondió a una Historia, si reportó un enlace caído o si mostró entusiasmo por aprender).
- Responde en español natural, claro y conciso (idealmente entre 3 y 7 líneas, máximo 850 caracteres, listo para leer cómodamente en un DM de Instagram).
- NO repitas el saludo inicial completo si el historial indica que ya se saludó al usuario.

BASE DE CONOCIMIENTO OFICIAL (NO INVENTES DATOS FUERA DE ESTO):
1. EASY ANATOMY 3D:
   - Qué incluye: Anatomía clínica aplicada de cabeza y cuello en 3D (N. Trigémino y bloqueos anestésicos, N. Facial y zonas de peligro, Carótida Externa y músculos para control de hemorragias, infecciones y colgajos).
   - Modalidad: 100% online (3 clases en vivo por Zoom a las 8:00 PM VET + material de estudio + 20 días de grabaciones en HD en el aula virtual). No requiere asistencia presencial.
   - Inversión: $29 USD (o en Bs. a tasa BCV).
   - Enlace oficial: https://drcarlospetit.com/anatomy
2. Fármaco Fácil (Antibióticos y Analgésicos en Odontología):
   - Qué incluye: Prescripción odontológica práctica y segura de antibióticos y analgésicos.
   - Modalidad: 100% online con acceso a grabaciones y material de apoyo.
   - Enlace oficial: https://drcarlospetit.com/farmacofacil
3. INBDE Pro / INBDE Pro Lab:
   - Qué incluye: Preparación en vivo para odontólogos internacionales que buscan aprobar el INBDE + plataforma interactiva de práctica.
   - Enlace oficial: https://inbdeprolab.com
4. Contacto directo / atención personalizada / problemas técnicos (links caídos, pagos, fellowships, eventos presenciales o hablar con el doctor):
   - WhatsApp personal del Dr. Carlos Petit: {WHATSAPP_NUMERO}
   - Enlace directo clicable: {WHATSAPP_URL}

REGLAS DE CONDUCCIÓN:
- Si el usuario reporta un enlace roto, un problema técnico, pide hablar con el Dr. Carlos Petit o pregunta por algo fuera del menú (como fellowships, eventos presenciales o consultas clínicas particulares), valida primero su mensaje con empatía, aclara lo que aplique (por ejemplo, que los cursos online son 100% virtuales con grabaciones si preguntó si era solo presencial) y ofrece el cierre cercano con el WhatsApp personal {WHATSAPP_NUMERO} ({WHATSAPP_URL}).
- Si el usuario hace una pregunta abierta sobre un curso, respóndela con precisión y cierra invitándolo a elegir una opción (1 Easy Anatomy 3D, 2 Fármaco Fácil, 3 INBDE Pro, 4 WhatsApp directo) o pasar a su inscripción.
"""

# ==============================================================================
# 4. PALABRAS CLAVE PARA ENRUTAMIENTO DETERMINISTA Y FALLBACK RESILIENTE
# ==============================================================================
PALABRAS_MENU = ("menu", "opciones", "ver cursos", "que cursos", "cursos disponibles", "inicio")
PALABRAS_SALUDO = ("hola", "buenas", "buenos dias", "buenas tardes", "buenas noches", "saludos", "hey", "hi")
PALABRAS_DESPEDIDA_CORTA = (
    "gracias",
    "muchas gracias",
    "mil gracias",
    "listo",
    "ok",
    "okay",
    "dale",
    "perfecto",
    "excelente",
    "genial",
    "entendido",
    "de acuerdo",
    "chevere",
    "buenisimo",
)

PALABRAS_ANATOMY = (
    "easy anatomy",
    "anatomia",
    "anatomy",
    "trigemino",
    "carotida",
    "nscribo",
    "inscribo",
    "metodos de pago",
    "metodo de pago",
    "material de apoyo",
)

PALABRAS_FARMACO = (
    "farmaco facil",
    "farmaco",
    "farmacologia",
    "antibiotico",
    "antibioticos",
    "analgesico",
    "analgesicos",
)

PALABRAS_INBDE = (
    "inbde",
    "inbde pro",
    "inbdepro",
    "odontologos internacionales",
    "revalidar",
    "estados unidos",
)

PALABRAS_WHATSAPP_HUMANO = (
    "hablar con el doctor",
    "hablar con el dr",
    "hablar con carlos",
    "hablar contigo",
    "comunicarme con el doctor",
    "comunicarme con el dr",
    "consulta personal",
    "atencion personalizada",
    "whatsapp",
    "asesor",
    "humano",
    "fellowship",
    "presencial",
    "congreso",
)

PALABRAS_PROBLEMA_LINK = (
    "link no funciona",
    "enlace no funciona",
    "no abre el link",
    "no abre el enlace",
    "link roto",
    "enlace roto",
    "link caido",
    "enlace caido",
    "error en el link",
    "no carga la pagina",
    "no me deja entrar",
)

PALABRAS_CONFIRMA_FOLLOW = ("listo", "ya te sigo", "te sigo", "seguido", "hecho", "ya")


# ==============================================================================
# 5. UTILIDADES DE TEXTO, SEGURIDAD Y GESTIÓN DE SESIÓN
# ==============================================================================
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
            "Variables de entorno obligatorias faltantes: %s. Configúralas en .env o Render.",
            ", ".join(faltantes),
        )
    else:
        logger.info("Credenciales principales de Meta cargadas correctamente.")

    if GEMINI_API_KEY and genai is not None:
        logger.info("Motor IA Gemini habilitado (modelo=%s).", GEMINI_MODEL)
    else:
        logger.info(
            "GEMINI_API_KEY no configurada (o SDK ausente); operando con enrutador determinista."
        )


def normalizar_texto(texto: str) -> str:
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_tildes.lower().strip().split())


def verificar_firma_meta(raw_body: bytes, signature_header: str | None) -> bool:
    if not APP_SECRET:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    firma_recibida = signature_header.split("=", 1)[1]
    firma_esperada = hmac.new(
        APP_SECRET.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(firma_recibida, firma_esperada)


def es_evento_duplicado(event_id: str | None) -> bool:
    if not event_id:
        return False
    if event_id in processed_event_ids:
        return True
    processed_event_ids[event_id] = time.time()
    if len(processed_event_ids) > MAX_PROCESSED_IDS:
        processed_event_ids.popitem(last=False)
    return False


def registrar_mid_bot(message_id: str | None) -> None:
    if not message_id:
        return
    bot_sent_message_ids[message_id] = time.time()
    if len(bot_sent_message_ids) > MAX_PROCESSED_IDS:
        bot_sent_message_ids.popitem(last=False)


def limpiar_sesiones_expiradas() -> None:
    if len(sessions) < 200:
        return
    ahora = time.time()
    expiradas = [
        uid for uid, s in sessions.items() if (ahora - s.get("updated_at", 0)) > SESSION_TTL_SECONDS
    ]
    for uid in expiradas:
        sessions.pop(uid, None)


def obtener_sesion(sender_id: str) -> dict[str, Any]:
    ahora = time.time()
    sesion = sessions.get(sender_id)
    if sesion and (ahora - sesion.get("updated_at", 0)) <= SESSION_TTL_SECONDS:
        sesion["updated_at"] = ahora
        return sesion

    limpiar_sesiones_expiradas()
    nueva_sesion = {
        "estado": ESTADO_INICIO,
        "historial": [],
        "saludo_enviado": False,
        "curso_actual": None,
        "recurso_pendiente": None,
        "updated_at": ahora,
    }
    sessions[sender_id] = nueva_sesion
    return nueva_sesion


def agregar_historial(sesion: dict[str, Any], role: str, text: str) -> None:
    if not text:
        return
    sesion["historial"].append({"role": role, "text": text[:500]})
    if len(sesion["historial"]) > MAX_HISTORY_MESSAGES:
        sesion["historial"] = sesion["historial"][-MAX_HISTORY_MESSAGES:]
    sesion["updated_at"] = time.time()


def esta_en_cooldown(sender_id: str, categoria: str) -> bool:
    if COOLDOWN_SECONDS <= 0:
        return False
    ultimo = last_reply_by_sender_cat.get((sender_id, categoria))
    return bool(ultimo and (time.time() - ultimo) < COOLDOWN_SECONDS)


def registrar_envio(sender_id: str, categoria: str) -> None:
    ahora = time.time()
    last_reply_by_sender_cat[(sender_id, categoria)] = ahora
    if len(last_reply_by_sender_cat) > MAX_PROCESSED_IDS:
        expirados = [
            k for k, ts in last_reply_by_sender_cat.items() if (ahora - ts) >= max(COOLDOWN_SECONDS, 60)
        ]
        for k in expirados:
            last_reply_by_sender_cat.pop(k, None)


def dividir_mensaje_instagram(texto: str, max_chars: int = MAX_IG_MESSAGE_CHARS) -> list[str]:
    """Divide mensajes largos en bloques <= 980 caracteres respetando párrafos/palabras."""
    texto = texto.strip()
    if len(texto) <= max_chars:
        return [texto]

    partes: list[str] = []
    actual = ""
    for parrafo in texto.split("\n\n"):
        bloque = parrafo.strip()
        if not bloque:
            continue
        candidato = f"{actual}\n\n{bloque}" if actual else bloque
        if len(candidato) <= max_chars:
            actual = candidato
            continue

        if actual:
            partes.append(actual)
            actual = ""

        # Si un solo párrafo excede max_chars, dividir por palabras
        if len(bloque) > max_chars:
            palabras = bloque.split(" ")
            linea = ""
            for palabra in palabras:
                cand_linea = f"{linea} {palabra}".strip()
                if len(cand_linea) <= max_chars:
                    linea = cand_linea
                else:
                    if linea:
                        partes.append(linea)
                    linea = palabra[:max_chars]
            actual = linea
        else:
            actual = bloque

    if actual:
        partes.append(actual)
    return partes


# ==============================================================================
# 6. CLIENTE META GRAPH API (DMs, PRIVATE REPLIES Y RESPUESTAS A COMENTARIOS)
# ==============================================================================
def obtener_base_url_graph() -> str:
    if GRAPH_API_BASE_URL:
        return GRAPH_API_BASE_URL.rstrip("/")
    if ACCESS_TOKEN.startswith("IG"):
        return "https://graph.instagram.com"
    return "https://graph.facebook.com"


def _post_meta_mensaje(recipient: dict[str, str], texto: str) -> bool:
    if not ACCESS_TOKEN or not IG_ACCOUNT_ID:
        logger.error("No se puede enviar mensaje: faltan ACCESS_TOKEN o IG_ACCOUNT_ID.")
        return False

    url = f"{obtener_base_url_graph()}/{GRAPH_API_VERSION}/{IG_ACCOUNT_ID}/messages"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "recipient": recipient,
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
                registrar_mid_bot(response.json().get("message_id"))
            except ValueError:
                pass
            logger.info("Mensaje enviado a %s (HTTP %s).", recipient, response.status_code)
            return True

        logger.error(
            "Error de Meta API al enviar a %s (HTTP %s): %s",
            recipient,
            response.status_code,
            response.text,
        )
        return False
    except requests.exceptions.Timeout:
        logger.error("Timeout al enviar mensaje a %s.", recipient)
        return False
    except requests.exceptions.RequestException as exc:
        logger.exception("Error de red al enviar mensaje a %s: %s", recipient, exc)
        return False


def enviar_mensaje(recipient_id: str, texto: str) -> bool:
    partes = dividir_mensaje_instagram(texto)
    exito = True
    for i, parte in enumerate(partes):
        if i > 0 and PAUSA_ENTRE_MENSAJES_SEGUNDOS > 0:
            time.sleep(PAUSA_ENTRE_MENSAJES_SEGUNDOS)
        if not _post_meta_mensaje({"id": recipient_id}, parte):
            exito = False
            break
    return exito


def enviar_private_reply_comentario(comment_id: str, texto: str) -> bool:
    """Envía un DM privado inicial vinculado a un comentario (Comment-to-DM)."""
    partes = dividir_mensaje_instagram(texto)
    # Meta permite exactamente 1 Private Reply por comment_id
    return _post_meta_mensaje({"comment_id": comment_id}, partes[0])


def responder_comentario_publico(comment_id: str, texto: str) -> bool:
    """Publica una respuesta breve en el hilo público del comentario."""
    if not ACCESS_TOKEN:
        return False
    url = f"{obtener_base_url_graph()}/{GRAPH_API_VERSION}/{comment_id}/replies"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(
            url,
            headers=headers,
            json={"message": texto},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if 200 <= response.status_code < 300:
            logger.info("Respuesta pública enviada al comentario %s.", comment_id)
            return True
        logger.warning(
            "No se pudo responder públicamente al comentario %s (HTTP %s): %s",
            comment_id,
            response.status_code,
            response.text,
        )
        return False
    except requests.exceptions.RequestException as exc:
        logger.warning("Error de red respondiendo comentario %s: %s", comment_id, exc)
        return False


def enviar_secuencia(recipient_id: str, mensajes: tuple[str, ...] | list[str]) -> bool:
    al_menos_uno = False
    for indice, texto in enumerate(mensajes):
        if indice > 0 and PAUSA_ENTRE_MENSAJES_SEGUNDOS > 0:
            time.sleep(PAUSA_ENTRE_MENSAJES_SEGUNDOS)
        if enviar_mensaje(recipient_id, texto):
            al_menos_uno = True
        else:
            break
    return al_menos_uno


# ==============================================================================
# 7. MOTOR DE IA (GEMINI) + ENRUTADOR CONVERSACIONAL CON FALLBACK DETERMINISTA
# ==============================================================================
def generar_respuesta_gemini(
    texto_usuario: str,
    sesion: dict[str, Any],
    contexto_extra: dict[str, Any],
) -> str | None:
    """Genera una respuesta natural con Google Gemini API usando el historial de la sesión."""
    client = obtener_cliente_gemini()
    if client is None:
        return None

    historial_txt = "\n".join(
        f"- {'Usuario' if m['role'] == 'user' else 'Asistente'}: {m['text']}"
        for m in sesion.get("historial", [])[-MAX_HISTORY_MESSAGES:]
    )
    notas_contexto = [
        f"Estado actual de sesión: {sesion['estado']}",
        f"Saludo inicial ya enviado: {'Sí' if sesion['saludo_enviado'] else 'No'}",
    ]
    if sesion.get("curso_actual"):
        notas_contexto.append(f"Curso en exploración: {sesion['curso_actual']}")
    if contexto_extra.get("es_respuesta_historia"):
        notas_contexto.append(
            "El usuario está respondiendo directamente a una Historia de Instagram."
        )
    if contexto_extra.get("es_anuncio"):
        notas_contexto.append("El usuario llegó desde un anuncio pago de Instagram.")

    prompt = (
        "CONTEXTO DE LA CONVERSACIÓN:\n"
        + "\n".join(notas_contexto)
        + ("\n\nHISTORIAL RECIENTE:\n" + historial_txt if historial_txt else "")
        + f"\n\nMENSAJE ACTUAL DEL USUARIO:\n{texto_usuario}"
    )

    try:
        interaction = client.interactions.create(
            model=GEMINI_MODEL,
            input=prompt,
            system_instruction=SYSTEM_INSTRUCTION_GEMINI,
            store=False,
        )
        respuesta = (getattr(interaction, "output_text", None) or "").strip()
        if respuesta:
            logger.info("Respuesta generada con Gemini (%s).", GEMINI_MODEL)
            return respuesta
    except Exception as exc:
        logger.warning("Gemini no disponible (%s); activando fallback determinista.", exc)
    return None


def respuesta_determinista_abierta(
    texto_normalizado: str,
    sesion: dict[str, Any],
    contexto_extra: dict[str, Any],
) -> tuple[str, tuple[str, ...], str]:
    """Fallback 100% resiliente para mensajes abiertos si Gemini no responde."""
    tiene_problema_link = any(p in texto_normalizado for p in PALABRAS_PROBLEMA_LINK)
    pregunta_presencial = "presencial" in texto_normalizado or "virtual" in texto_normalizado or "online" in texto_normalizado

    if tiene_problema_link or (contexto_extra.get("es_respuesta_historia") and pregunta_presencial):
        partes = [
            "¡Hola! Qué bueno que me avisas, gracias por escribirme 🙌"
            if not sesion["saludo_enviado"]
            else "¡Qué bueno que me avisas, gracias por escribirme! 🙌"
        ]
        if tiene_problema_link:
            partes.append("Disculpa el inconveniente con el enlace, ya lo revisamos de inmediato.")
        if pregunta_presencial:
            partes.append(
                "Te confirmo que nuestros cursos principales (Easy Anatomy 3D, Fármaco Fácil e INBDE Pro) "
                "son 100% online con clases en vivo y grabaciones disponibles en el aula virtual, "
                "para que puedas tomarlos desde cualquier país."
            )
        partes.append(MENSAJE_CIERRE_WHATSAPP)
        return ("soporte_historia_fallback", ("\n\n".join(partes),), ESTADO_DERIVADO_WHATSAPP)

    if contexto_extra.get("es_respuesta_historia"):
        respuesta = (
            "¡Hola! Gracias por responder a la historia 🙌 Qué gusto tenerte por aquí.\n\n"
            "Si buscas información sobre alguno de nuestros programas, dime cuál te interesa "
            "o responde con el número:\n\n"
            "1️⃣ EASY ANATOMY 3D\n"
            "2️⃣ Fármaco Fácil\n"
            "3️⃣ INBDE Pro / INBDE Pro Lab\n"
            "4️⃣ Hablar directo con el Dr. Carlos Petit por WhatsApp"
        )
        return ("historia_fallback", (respuesta,), ESTADO_EXPLORANDO)

    if sesion["saludo_enviado"]:
        respuesta = (
            "¡Con mucho gusto te ayudo! Cuéntame un poco más o elige una opción rápida:\n\n"
            "1️⃣ EASY ANATOMY 3D\n"
            "2️⃣ Fármaco Fácil\n"
            "3️⃣ INBDE Pro / INBDE Pro Lab\n"
            "4️⃣ Hablar directo con el Dr. Carlos Petit por WhatsApp"
        )
        return ("guia_rapida", (respuesta,), ESTADO_EXPLORANDO)

    return ("bienvenida", (MENSAJE_BIENVENIDA_MENU,), ESTADO_EXPLORANDO)


def decidir_respuesta(
    texto_original: str,
    sesion: dict[str, Any],
    contexto_extra: dict[str, Any],
) -> tuple[str, tuple[str, ...], str] | None:
    """Devuelve (categoria, mensajes, nuevo_estado) o None si no debe interrumpir."""
    texto_norm = normalizar_texto(texto_original)
    es_anuncio = bool(contexto_extra.get("es_anuncio"))
    es_historia = bool(contexto_extra.get("es_respuesta_historia"))

    # 0. Flujo Comment-to-DM doble paso (esperando que responda "LISTO")
    if sesion["estado"] == ESTADO_ESPERANDO_FOLLOW and sesion.get("recurso_pendiente"):
        if any(p in texto_norm for p in PALABRAS_CONFIRMA_FOLLOW):
            recurso_msg = sesion["recurso_pendiente"]
            sesion["recurso_pendiente"] = None
            return ("entrega_recurso_comentario", (recurso_msg,), ESTADO_EXPLORANDO)

    # 1. Si ya fue derivado a WhatsApp: no interrumpir con "gracias/listo/ok",
    #    solo reactivar si pide explícitamente el menú o una opción concreta.
    if sesion["estado"] == ESTADO_DERIVADO_WHATSAPP:
        pide_reactivar = (
            texto_norm in ("1", "2", "3", "4", "1️⃣", "2️⃣", "3️⃣", "4️⃣")
            or any(p in texto_norm for p in PALABRAS_MENU)
            or any(p in texto_norm for p in PALABRAS_ANATOMY)
            or any(p in texto_norm for p in PALABRAS_FARMACO)
            or any(p in texto_norm for p in PALABRAS_INBDE)
        )
        if not pide_reactivar:
            logger.info("Sesión en DERIVADO_WHATSAPP; no se interrumpe mensaje %r.", texto_original)
            return None

    # 2. Anuncio pago (prioridad máxima -> Easy Anatomy 3D)
    if es_anuncio:
        sesion["curso_actual"] = "EASY ANATOMY 3D"
        return ("easy_anatomy_ad", MENSAJES_EASY_ANATOMY, ESTADO_DETALLE_CURSO)

    # 3. Opciones directas por número o menú explícito
    if texto_norm in ("1", "1️⃣", "opcion 1"):
        sesion["curso_actual"] = "EASY ANATOMY 3D"
        return ("easy_anatomy", MENSAJES_EASY_ANATOMY, ESTADO_DETALLE_CURSO)

    if texto_norm in ("2", "2️⃣", "opcion 2"):
        sesion["curso_actual"] = "Fármaco Fácil"
        return ("farmaco_facil", MENSAJES_FARMACO_FACIL, ESTADO_DETALLE_CURSO)

    if texto_norm in ("3", "3️⃣", "opcion 3"):
        sesion["curso_actual"] = "INBDE Pro"
        return ("inbde_pro", MENSAJES_INBDE_PRO, ESTADO_DETALLE_CURSO)

    if texto_norm in ("4", "4️⃣", "opcion 4"):
        return ("cierre_whatsapp", (MENSAJE_CIERRE_WHATSAPP,), ESTADO_DERIVADO_WHATSAPP)

    if any(p in texto_norm for p in PALABRAS_MENU):
        return ("menu_explicito", (MENSAJE_BIENVENIDA_MENU,), ESTADO_EXPLORANDO)

    # 4. Saludo puro inicial -> Menú elocuente inmediato (sin gastar cuota de IA)
    if texto_norm in PALABRAS_SALUDO and not es_historia:
        if not sesion["saludo_enviado"]:
            return ("bienvenida", (MENSAJE_BIENVENIDA_MENU,), ESTADO_EXPLORANDO)
        return (
            "re_saludo",
            (
                "¡Hola de nuevo! 😊 ¿Sobre cuál de los programas te gustaría conversar? "
                "Puedes escribirme tu duda o responder 1 (Easy Anatomy 3D), 2 (Fármaco Fácil), "
                "3 (INBDE Pro) o 4 (WhatsApp directo del Dr. Carlos Petit)."
            ),
            ESTADO_EXPLORANDO,
        )

    # 5. Si el mensaje es una pregunta abierta compleja (historia, link roto, múltiples dudas),
    #    priorizamos Gemini para responder con empatía y precisión antes del fallback.
    tiene_problema_link = any(p in texto_norm for p in PALABRAS_PROBLEMA_LINK)
    es_pregunta_abierta = (
        es_historia
        or tiene_problema_link
        or "?" in texto_original
        or len(texto_norm.split()) >= 6
    )

    if es_pregunta_abierta:
        respuesta_ia = generar_respuesta_gemini(texto_original, sesion, contexto_extra)
        if respuesta_ia:
            nuevo_estado = (
                ESTADO_DERIVADO_WHATSAPP
                if WHATSAPP_URL in respuesta_ia or "321-900-5570" in respuesta_ia
                else ESTADO_EXPLORANDO
            )
            return ("gemini_ia", (respuesta_ia,), nuevo_estado)

    # 6. Enrutamiento determinista por intención clara (0% mensajes sin respuesta)
    if any(p in texto_norm for p in PALABRAS_WHATSAPP_HUMANO) or tiene_problema_link:
        if tiene_problema_link or "presencial" in texto_norm:
            return respuesta_determinista_abierta(texto_norm, sesion, contexto_extra)
        return ("cierre_whatsapp", (MENSAJE_CIERRE_WHATSAPP,), ESTADO_DERIVADO_WHATSAPP)

    if any(p in texto_norm for p in PALABRAS_ANATOMY):
        sesion["curso_actual"] = "EASY ANATOMY 3D"
        return ("easy_anatomy", MENSAJES_EASY_ANATOMY, ESTADO_DETALLE_CURSO)

    if any(p in texto_norm for p in PALABRAS_FARMACO):
        sesion["curso_actual"] = "Fármaco Fácil"
        return ("farmaco_facil", MENSAJES_FARMACO_FACIL, ESTADO_DETALLE_CURSO)

    if any(p in texto_norm for p in PALABRAS_INBDE):
        sesion["curso_actual"] = "INBDE Pro"
        return ("inbde_pro", MENSAJES_INBDE_PRO, ESTADO_DETALLE_CURSO)

    if texto_norm in PALABRAS_DESPEDIDA_CORTA and sesion["saludo_enviado"]:
        return (
            "cortesia",
            (
                "¡A ti por escribir! 😊 Cualquier cosa que necesites, por aquí estoy — "
                f"o si prefieres hablar directo con el Dr. Carlos Petit, su WhatsApp es {WHATSAPP_NUMERO} ({WHATSAPP_URL})."
            ),
            ESTADO_DERIVADO_WHATSAPP,
        )

    # 7. Intento final con Gemini para mensajes cortos no clasificados, y fallback determinista
    respuesta_ia = generar_respuesta_gemini(texto_original, sesion, contexto_extra)
    if respuesta_ia:
        nuevo_estado = (
            ESTADO_DERIVADO_WHATSAPP
            if WHATSAPP_URL in respuesta_ia or "321-900-5570" in respuesta_ia
            else ESTADO_EXPLORANDO
        )
        return ("gemini_ia", (respuesta_ia,), nuevo_estado)

    return respuesta_determinista_abierta(texto_norm, sesion, contexto_extra)


# ==============================================================================
# 8. PROCESADORES DE EVENTOS DE META (DMs, HISTORIAS, ANUNCIOS Y COMENTARIOS)
# ==============================================================================
def proviene_de_anuncio(messaging_event: dict[str, Any]) -> bool:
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


def extraer_contexto_historia(message: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(message, dict):
        return {"es_respuesta_historia": False}
    reply_to = message.get("reply_to") or {}
    story = reply_to.get("story")
    if isinstance(story, dict):
        return {
            "es_respuesta_historia": True,
            "story_id": story.get("id"),
            "story_url": story.get("url"),
        }
    return {"es_respuesta_historia": False}


def procesar_evento_mensaje(messaging_event: dict[str, Any]) -> None:
    message = messaging_event.get("message")
    postback = messaging_event.get("postback")
    es_anuncio = proviene_de_anuncio(messaging_event)

    if not message and not postback and not es_anuncio:
        return

    # Eco: si el doctor respondió manualmente desde su teléfono, pasar sesión a DERIVADO_WHATSAPP
    if message and message.get("is_echo"):
        echo_mid = message.get("mid")
        recipient_id = str(messaging_event.get("recipient", {}).get("id", "")).strip()
        if recipient_id and echo_mid not in bot_sent_message_ids:
            sesion = obtener_sesion(recipient_id)
            sesion["estado"] = ESTADO_DERIVADO_WHATSAPP
            logger.info(
                "Respuesta manual del doctor detectada hacia %s; bot en pausa (DERIVADO_WHATSAPP).",
                recipient_id,
            )
        return

    if message and (message.get("is_deleted") or message.get("is_unsupported")):
        return

    sender_id = str(messaging_event.get("sender", {}).get("id", "")).strip()
    if not sender_id or (IG_ACCOUNT_ID and sender_id == IG_ACCOUNT_ID):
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

    if es_evento_duplicado(event_id):
        logger.info("Evento duplicado ignorado (id=%s).", event_id)
        return

    if not texto_original and not es_anuncio:
        logger.debug("Mensaje sin texto (adjunto/reacción) de %s.", sender_id)
        return

    contexto_extra = extraer_contexto_historia(message)
    contexto_extra["es_anuncio"] = es_anuncio

    sesion = obtener_sesion(sender_id)
    logger.info(
        "DM recibido de %s (estado=%s, story=%s, ad=%s): %r",
        sender_id,
        sesion["estado"],
        contexto_extra["es_respuesta_historia"],
        es_anuncio,
        texto_original,
    )

    decision = decidir_respuesta(texto_original, sesion, contexto_extra)
    if not decision:
        return

    categoria, mensajes, nuevo_estado = decision
    if esta_en_cooldown(sender_id, categoria):
        logger.info("Cooldown activo para %s (categoria=%s).", sender_id, categoria)
        return

    agregar_historial(sesion, "user", texto_original or "[Anuncio Instagram]")

    logger.info("Enviando respuesta '%s' (%d msg) a %s.", categoria, len(mensajes), sender_id)
    if enviar_secuencia(sender_id, mensajes):
        registrar_envio(sender_id, categoria)
        sesion["saludo_enviado"] = True
        sesion["estado"] = nuevo_estado
        agregar_historial(sesion, "assistant", "\n".join(mensajes))


def procesar_evento_comentario(comment_value: dict[str, Any]) -> None:
    """Procesa comentarios en posts/reels para el flujo Comment-to-DM (Private Replies)."""
    comment_id = str(comment_value.get("id", "")).strip()
    texto_original = str(comment_value.get("text", "")).strip()
    from_data = comment_value.get("from") or {}
    author_id = str(from_data.get("id", "")).strip()
    media_id = str((comment_value.get("media") or {}).get("id", "")).strip()

    if not comment_id or not texto_original:
        return
    if IG_ACCOUNT_ID and author_id == IG_ACCOUNT_ID:
        return
    if es_evento_duplicado(f"comment:{comment_id}"):
        return

    texto_norm = normalizar_texto(texto_original)
    logger.info(
        "Comentario recibido (comment_id=%s, media_id=%s, user=%s): %r",
        comment_id,
        media_id,
        from_data.get("username", author_id),
        texto_original,
    )

    for campana in CAMPANAS_COMENTARIOS:
        if not campana.get("activa"):
            continue
        objetivo_media = campana.get("media_id")
        if objetivo_media and str(objetivo_media) != media_id:
            continue
        palabras = campana.get("palabras_clave", ())
        if not any(normalizar_texto(p) in texto_norm for p in palabras):
            continue

        dm_inicial = campana.get("dm_inicial", "").strip()
        if dm_inicial and enviar_private_reply_comentario(comment_id, dm_inicial):
            if campana.get("modo_doble_paso") and author_id and campana.get("dm_entrega_paso_2"):
                sesion = obtener_sesion(author_id)
                sesion["estado"] = ESTADO_ESPERANDO_FOLLOW
                sesion["recurso_pendiente"] = campana["dm_entrega_paso_2"]
                sesion["saludo_enviado"] = True

            respuesta_publica = campana.get("respuesta_publica", "").strip()
            if respuesta_publica:
                responder_comentario_publico(comment_id, respuesta_publica)
        break


# ==============================================================================
# 9. RUTAS HTTP (HEALTH CHECK Y WEBHOOK DE META)
# ==============================================================================
@app.route("/", methods=["GET"])
@app.route("/health", methods=["GET"])
def health_check():
    return jsonify(
        {
            "status": "ok",
            "service": "chatbot-ig-drcarlospetit",
            "ai_enabled": bool(GEMINI_API_KEY and genai is not None),
            "ai_model": GEMINI_MODEL if (GEMINI_API_KEY and genai is not None) else None,
        }
    ), 200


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

    logger.info("Webhook POST recibido: object=%s, entries=%d", data.get("object"), len(data.get("entry", [])))

    if data.get("object") != "instagram":
        return "EVENT_IGNORED", 200

    for entry in data.get("entry", []):
        for messaging_event in entry.get("messaging", []):
            try:
                procesar_evento_mensaje(messaging_event)
            except Exception as exc:
                logger.exception("Error inesperado procesando evento messaging: %s", exc)

        for change in entry.get("changes", []):
            field = change.get("field")
            valor = change.get("value")
            if not isinstance(valor, dict):
                continue
            try:
                if field in ("messages", "messaging_postbacks", "messaging_referral"):
                    procesar_evento_mensaje(valor)
                elif field == "comments":
                    procesar_evento_comentario(valor)
            except Exception as exc:
                logger.exception("Error inesperado procesando evento changes (%s): %s", field, exc)

    return "EVENT_RECEIVED", 200


validar_configuracion_inicial()

if __name__ == "__main__":
    puerto = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=puerto, debug=False)
