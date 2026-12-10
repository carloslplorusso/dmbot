# Plan de Implementación: Comment-to-DM (DM Automático por Comentarios)

Este documento deja toda la arquitectura y los pasos listos para activar la tendencia **Comment-to-DM** en `@drcarlospetit` usando exclusivamente **Python + Flask + Meta Graph API oficial + Render Free Tier** (sin ManyChat ni plataformas de pago).

---

## 1. Cómo funciona el flujo (Estándar Oficial de Meta)

1. **Un usuario comenta una palabra clave** en un Post o Reel de `@drcarlospetit` (ejemplo: *"GUÍA"*, *"ANATOMY"*, *"QUIERO"*).
2. **Meta envía el evento al Webhook** (`POST /webhook` -> `entry[].changes[]` con `field: "comments"`, trayendo `comment_id`, `text`, `from.id`, `from.username` y `media.id`).
3. **Validaciones de seguridad en `app.py`:**
   - Ignora comentarios hechos por tu propia cuenta (`@drcarlospetit` / `IG_ACCOUNT_ID`) para evitar bucles.
   - Deduplica por `comment_id` para no responder dos veces si Meta reintenta el webhook.
   - Comprueba si coincide con alguna campaña activa en `CAMPANAS_COMENTARIOS` (por `media_id` específico o global en cualquier post + palabra clave normalizada sin tildes ni mayúsculas).
4. **Acciones automáticas del bot:**
   - **Acción A — DM Automático (Private Reply oficial de Meta):**
     Envía un mensaje directo privado vinculado al comentario usando:
     ```json
     POST /{IG_ACCOUNT_ID}/messages
     {
       "recipient": { "comment_id": "<COMMENT_ID>" },
       "message": { "text": "..." }
     }
     ```
     > **Regla importante de Meta:** Con `comment_id`, Meta permite enviar **1 mensaje privado inicial** (Private Reply) dentro de los 7 días del comentario. Si el usuario responde a ese DM, se abre la ventana completa de 24 horas y entra al flujo conversacional normal con IA.
   - **Acción B — Respuesta pública al comentario (opcional, recomendada para alcance):**
     Responde brevemente al comentario en el post mediante `POST /{comment_id}/replies` (ejemplo: *"¡Listo! Te acabo de enviar el enlace por DM 📩 Revisa tu bandeja de mensajes."*). Esto duplica los comentarios del post y mejora el alcance orgánico en Instagram.

---

## 2. Dos modalidades disponibles para pedir que te sigan

Puedes elegir cualquiera de estas dos estrategias en cada campaña:

### Modalidad A — Entrega directa + Invitación cercana a seguirte (Mayor conversión, 1 paso)
- **DM automático:**
  > ¡Hola! Gracias por comentar en el post 🙌
  >
  > Aquí tienes el acceso directo al contenido prometido:
  > `https://drcarlospetit.com/tu-recurso`
  >
  > Si aún no me sigues en **@drcarlospetit**, toca **Seguir** para no perderte las próximas clases en vivo, guías clínicas y recursos gratuitos de cirugía y odontología. ¡Cualquier duda, escríbeme por aquí!

### Modalidad B — Doble paso (Pide seguirte + responder "LISTO" para liberar el enlace)
- **Paso 1 (DM Private Reply al comentar):**
  > ¡Hola! Qué bueno que te interesó este material 🙌
  >
  > Para recibir el enlace directo, asegúrate de seguir a **@drcarlospetit** y respóndeme aquí la palabra **LISTO** (así desbloqueas el acceso de inmediato).
- **Paso 2 (Cuando el usuario responde "LISTO"):**
  - El bot detecta su estado `ESPERANDO_FOLLOW_RECURSO` y le envía al instante el enlace del recurso + una invitación a explorar los cursos o escribir por WhatsApp si tiene dudas.

> *Nota técnica oficial:* La API pública de Instagram no expone un endpoint para verificar programáticamente si un usuario específico ya sigue tu cuenta (por privacidad de Meta); tanto ManyChat como soluciones propias usan la Modalidad A (confianza + alta conversión) o la Modalidad B (micro-compromiso respondiendo "LISTO").

---

## 3. Requisitos en Meta for Developers (Checklist)

- [x] Permiso `instagram_manage_comments` concedido en el token de acceso.
- [x] Permiso `instagram_manage_messages` concedido en el token de acceso.
- [ ] Campo **`comments`** marcado como **Suscrito** en Meta -> Webhooks (`https://dmbot-1jas.onrender.com/webhook`).
- [ ] App en modo **Publicado (Live)** y con **Acceso Avanzado** (*App Review*) aprobado para que funcione con cualquier seguidor público (en *Acceso Estándar* solo dispara con cuentas con rol en la app).

---

## 4. Qué necesitas pasarme cuando tengas listo tu Post o Reel

Cuando quieras activar una campaña nueva, solo pásame estos **5 datos** y lo aplico y despliego en menos de 1 minuto:

1. **Alcance:** ¿Aplica a un **post/reel específico** (pásame la URL o la fecha/título para obtener su `media_id`) o a **cualquier post** donde comenten esa palabra?
2. **Palabra(s) clave del comentario:** (ej. `GUIA`, `ANATOMY`, `PDF`, `QUIERO`).
3. **Modalidad:** ¿**A** (entrega directa + invitación a seguirte) o **B** (pedir que te sigan y respondan `LISTO` para enviar el link)?
4. **Enlace del contenido:** (URL exacta del PDF, video, clase o landing).
5. **Respuesta pública en el post:** ¿Quieres que el bot también responda al comentario en público (ej. *"¡Enviado por DM! 📩"*)? *(Sí / No)*.

---

## 5. Estructura ya preparada en `app.py`

En `C:\chatbot_ig\app.py` ya queda lista la lista `CAMPANAS_COMENTARIOS` con este formato:

```python
CAMPANAS_COMENTARIOS = [
    # Ejemplo desactivado hasta que nos des tu post y mensaje real:
    # {
    #     "id": "guia_clinica_01",
    #     "activa": True,
    #     "media_id": None,  # None = cualquier post/reel, o el ID numérico del post específico
    #     "palabras_clave": ("guia", "pdf", "quiero"),
    #     "modo_doble_paso": False,  # True = pide seguir + responder "LISTO" antes del link
    #     "dm_inicial": (
    #         "¡Hola! Gracias por comentar 🙌 Aquí tienes el contenido prometido:\n"
    #         "https://drcarlospetit.com/recurso\n\n"
    #         "Si aún no me sigues en @drcarlospetit, dale a Seguir para recibir más guías y clases gratuitas."
    #     ),
    #     "dm_entrega_paso_2": "",  # Solo usado si modo_doble_paso=True
    #     "respuesta_publica": "¡Listo! Te lo acabo de enviar por DM 📩 Revisa tu bandeja de mensajes.",
    # }
]
```

### Cómo obtener el `media_id` de un Post/Reel específico (cuando lo tengas)
Con tu token ya configurado, solo ejecutamos:
```powershell
Invoke-RestMethod "https://graph.facebook.com/v21.0/17841401110825246/media?fields=id,caption,permalink,timestamp&limit=5&access_token=TU_TOKEN"
```
Copiamos el `id` del post exacto, lo pegamos en `"media_id"`, hacemos `git push origin main` y Render lo activa automáticamente en ~35 segundos.
