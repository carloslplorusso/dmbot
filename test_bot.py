"""Batería de pruebas automatizadas para el chatbot conversacional de @drcarlospetit."""
from unittest.mock import patch

import app as bot


def reset_state() -> None:
    bot.sessions.clear()
    bot.processed_event_ids.clear()
    bot.bot_sent_message_ids.clear()
    bot.last_reply_by_sender_cat.clear()
    bot.PAUSA_ENTRE_MENSAJES_SEGUNDOS = 0
    bot.ASYNC_WEBHOOK_PROCESSING = False


def test_escenario_1_saludo_y_menu():
    reset_state()
    client = bot.app.test_client()
    enviados = []

    with patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True):
        r = client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [
                    {
                        "messaging": [
                            {"sender": {"id": "u_saludo"}, "message": {"mid": "m_s1", "text": "Hola"}}
                        ]
                    }
                ],
            },
        )
    assert r.status_code == 200
    assert len(enviados) == 1
    msg = enviados[0][1]
    assert "Dr. Carlos Petit Lorusso" in msg
    assert "EASY ANATOMY 3D" in msg
    assert "INBDE Pro" in msg
    assert "Fármaco Fácil" in msg
    assert bot.sessions["u_saludo"]["estado"] == bot.ESTADO_EXPLORANDO
    assert bot.sessions["u_saludo"]["saludo_enviado"] is True

    # Saludo más largo ("Hola doctor, ¿cómo está?") también debe enviar el menú exacto sin llamar a Gemini
    enviados.clear()
    with (
        patch.object(bot, "generar_respuesta_gemini", side_effect=AssertionError("No debe llamar a Gemini en saludo")),
        patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True),
    ):
        r2 = client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [
                    {
                        "messaging": [
                            {"sender": {"id": "u_saludo2"}, "message": {"mid": "m_s2", "text": "Hola doctor, ¿cómo está?"}}
                        ]
                    }
                ],
            },
        )
    assert r2.status_code == 200 and enviados[0][1] == bot.MENSAJE_BIENVENIDA_MENU
    print("[OK] Escenario 1: Saludo elocuente + menú de 4 opciones")


def test_escenario_2_opciones_concretas():
    reset_state()
    client = bot.app.test_client()
    enviados = []

    with patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True):
        # Opción 2: Easy Anatomy 3D
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_c1"}, "message": {"mid": "m_c1", "text": "2"}}]}],
            },
        )
        assert len(enviados) == 2
        assert "EASY ANATOMY 3D" in enviados[0][1]
        assert enviados[1][1] == "https://drcarlospetit.com/anatomy"
        assert bot.sessions["u_c1"]["estado"] == bot.ESTADO_DETALLE_CURSO

        # Opción 4: Fármaco Fácil (y también por texto natural)
        enviados.clear()
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_c2"}, "message": {"mid": "m_c2", "text": "4"}}]}],
            },
        )
        assert len(enviados) == 2
        assert "Fármaco Fácil" in enviados[0][1]
        assert enviados[1][1] == "https://drcarlospetit.com/farmacofacil"

        # Opción 3: INBDE Pro
        enviados.clear()
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_c3"}, "message": {"mid": "m_c3", "text": "3"}}]}],
            },
        )
        assert len(enviados) == 1
        assert "¿En qué etapa de tu proceso hacia el INBDE te encuentras?" in enviados[0][1]

    print("[OK] Escenario 2: Opciones concretas (Easy Anatomy, Fármaco Fácil, INBDE Pro)")


def test_escenario_3_historia_y_link_caido_con_fallback_y_gemini():
    reset_state()
    client = bot.app.test_client()
    enviados = []

    payload_historia = {
        "object": "instagram",
        "entry": [
            {
                "messaging": [
                    {
                        "sender": {"id": "u_hist"},
                        "message": {
                            "mid": "m_h1",
                            "text": "Oye este link no funciona, ¿esto es presencial solamente? ¡Yo quiero!",
                            "reply_to": {"story": {"id": "story_99", "url": "https://cdn.ig/story.jpg"}},
                        },
                    }
                ]
            }
        ],
    }

    # 3A: Fallback determinista (cuando Gemini no está disponible)
    with (
        patch.object(bot, "generar_respuesta_gemini", return_value=None),
        patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True),
    ):
        r = client.post("/webhook", json=payload_historia)
    assert r.status_code == 200
    assert len(enviados) == 1
    assert "100% online" in enviados[0][1]
    assert "+1 321-900-5570" in enviados[0][1]
    assert "https://wa.me/13219005570" in enviados[0][1]

    # 3B: Con Gemini activo (simulado)
    reset_state()
    enviados.clear()
    respuesta_mock_ia = (
        "¡Qué bueno que me avisas sobre el enlace! Te confirmo que nuestros cursos son 100% online "
        "con clases en vivo y grabaciones. Para pasarte el enlace funcionando ahora mismo, escríbeme a "
        "+1 321-900-5570 (https://wa.me/13219005570)."
    )
    with (
        patch.object(bot, "generar_respuesta_gemini", return_value=respuesta_mock_ia),
        patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True),
    ):
        r = client.post("/webhook", json=payload_historia)
    assert r.status_code == 200
    assert len(enviados) == 1
    assert enviados[0][1] == respuesta_mock_ia
    assert bot.sessions["u_hist"]["estado"] == bot.ESTADO_DERIVADO_WHATSAPP
    print("[OK] Escenario 3: Respuesta a Historia + link caído (Gemini + fallback determinista)")


def test_escenario_4_hablar_con_doctor_whatsapp_y_silencio():
    reset_state()
    client = bot.app.test_client()
    enviados = []

    with patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True):
        # Pide hablar con el doctor (Opción 1)
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_doc"}, "message": {"mid": "m_d1", "text": "1"}}]}],
            },
        )
        assert len(enviados) == 1
        assert "+1 321-900-5570" in enviados[0][1]
        assert "https://wa.me/13219005570" in enviados[0][1]
        assert bot.sessions["u_doc"]["estado"] == bot.ESTADO_DERIVADO_WHATSAPP

        # Responde "Gracias" -> el bot NO debe interrumpir
        enviados.clear()
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_doc"}, "message": {"mid": "m_d2", "text": "Gracias!"}}]}],
            },
        )
        assert len(enviados) == 0

        # Si vuelve a pedir explícitamente "menú", se reactiva
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_doc"}, "message": {"mid": "m_d3", "text": "menú"}}]}],
            },
        )
        assert len(enviados) == 1
        assert "EASY ANATOMY 3D" in enviados[0][1]

    print("[OK] Escenario 4: Cierre cercano WhatsApp + pausa inteligente + reactivación por 'menú'")


def test_escenario_5_comment_to_dm_y_division_1000_chars():
    reset_state()
    client = bot.app.test_client()
    enviados = []
    publicos = []

    campana_prueba = [
        {
            "id": "test_guia",
            "activa": True,
            "media_id": "media_123",
            "palabras_clave": ("guia",),
            "modo_doble_paso": True,
            "dm_inicial": "¡Hola! Sígueme en @drcarlospetit y responde LISTO para recibir la guía.",
            "dm_entrega_paso_2": "¡Gracias por seguirme! Aquí tienes tu guía: https://drcarlospetit.com/guia",
            "respuesta_publica": "¡Te envié un DM! 📩",
        }
    ]

    with (
        patch.object(bot, "CAMPANAS_COMENTARIOS", campana_prueba),
        patch.object(bot, "_post_meta_mensaje", side_effect=lambda rec, txt: enviados.append((rec, txt)) or True),
        patch.object(bot, "responder_comentario_publico", side_effect=lambda cid, txt: publicos.append((cid, txt)) or True),
    ):
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "comments",
                                "value": {
                                    "id": "comm_777",
                                    "text": "Quiero la guía!",
                                    "from": {"id": "u_comm", "username": "colega_test"},
                                    "media": {"id": "media_123"},
                                },
                            }
                        ]
                    }
                ],
            },
        )
        assert len(enviados) == 1
        assert enviados[0][0] == {"comment_id": "comm_777"}
        assert len(publicos) == 1 and publicos[0][0] == "comm_777"

        # Paso 2: Usuario responde "LISTO" en DM
        enviados.clear()
        client.post(
            "/webhook",
            json={
                "object": "instagram",
                "entry": [{"messaging": [{"sender": {"id": "u_comm"}, "message": {"mid": "m_f2", "text": "LISTO"}}]}],
            },
        )
        assert len(enviados) == 1
        assert "https://drcarlospetit.com/guia" in enviados[0][1]

    # División automática > 1000 chars
    texto_largo = ("Párrafo de prueba clínica muy detallado. " * 20 + "\n\n") * 3
    partes = bot.dividir_mensaje_instagram(texto_largo)
    assert len(partes) >= 2 and all(len(p) <= bot.MAX_IG_MESSAGE_CHARS for p in partes)
    print("[OK] Escenario 5: Comment-to-DM (Private Reply + doble paso) y división <1000 chars")


if __name__ == "__main__":
    test_escenario_1_saludo_y_menu()
    test_escenario_2_opciones_concretas()
    test_escenario_3_historia_y_link_caido_con_fallback_y_gemini()
    test_escenario_4_hablar_con_doctor_whatsapp_y_silencio()
    test_escenario_5_comment_to_dm_y_division_1000_chars()
    print("\nALL CONVERSATIONAL BOT TESTS PASSED!")
