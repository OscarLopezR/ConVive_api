import logging
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from html import escape

from .config import settings
from .database import SessionLocal
from .models import RegistroCorreo

logger = logging.getLogger("convive.email")

SMTP_TIMEOUT_SECONDS = 15
RESET_SUBJECT = "Recupera tu contraseña de ConVive"

# Paleta del front (fondo oscuro con acento lima).
BG = "#09090b"
CARD = "#18181b"
ACCENT = "#ccff00"
MUTED = "#a1a1aa"


def _build_message(to: str, subject: str, text: str, html: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_FROM
    msg["To"] = to
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    return msg


def _send(msg: EmailMessage) -> None:
    context = ssl.create_default_context()
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS) as smtp:
        smtp.starttls(context=context)
        if settings.SMTP_USER:
            smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        smtp.send_message(msg)


def reset_email_content(link: str) -> tuple[str, str]:
    minutes = settings.RESET_TOKEN_MINUTES
    text = (
        f"Recibimos una solicitud para cambiar tu contraseña de ConVive.\n\n"
        f"Usa este enlace (vence en {minutes} minutos y solo puede usarse una vez):\n{link}\n\n"
        "Si no lo solicitaste, ignora este mensaje: tu contraseña no cambiará."
    )
    return text, _reset_html(escape(link, quote=True), minutes)


def _reset_html(link: str, minutes: int) -> str:
    """HTML compatible con Gmail: tablas y estilos en línea (sin CSS externo ni imágenes)."""
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    return f"""\
<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>{RESET_SUBJECT}</title>
</head>
<body style="margin:0;padding:0;background-color:{BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">
  Elige una nueva contraseña para tu cuenta de ConVive. El enlace vence en {minutes} minutos.
</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="background-color:{BG};">
  <tr>
    <td align="center" style="padding:40px 16px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:520px;">
        <tr>
          <td align="left" style="padding:0 8px 24px;font-family:{font};font-size:24px;font-weight:800;letter-spacing:-0.5px;color:#ffffff;">
            Con<span style="color:{ACCENT};">Vive</span>
          </td>
        </tr>
        <tr>
          <td bgcolor="{CARD}" style="background-color:{CARD};border:1px solid #27272a;border-top:3px solid {ACCENT};border-radius:24px;padding:40px 32px;">
            <p style="margin:0;font-family:{font};font-size:12px;font-weight:600;letter-spacing:1.5px;text-transform:uppercase;color:{ACCENT};">
              Recuperar contraseña
            </p>
            <h1 style="margin:12px 0 0;font-family:{font};font-size:30px;line-height:1.15;font-weight:800;letter-spacing:-0.5px;color:#ffffff;">
              Volvamos a <span style="color:{ACCENT};">encontrarnos.</span>
            </h1>
            <p style="margin:16px 0 0;font-family:{font};font-size:15px;line-height:1.6;color:{MUTED};">
              Recibimos una solicitud para cambiar la contraseña de tu cuenta de ConVive.
              Pulsa el botón para elegir una nueva.
            </p>
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:28px 0 0;">
              <tr>
                <td align="center" bgcolor="{ACCENT}" style="background-color:{ACCENT};border-radius:999px;">
                  <a href="{link}" target="_blank" style="display:inline-block;padding:14px 32px;font-family:{font};font-size:16px;font-weight:700;color:#0f172a;text-decoration:none;border-radius:999px;">
                    Elegir nueva contraseña
                  </a>
                </td>
              </tr>
            </table>
            <p style="margin:24px 0 0;font-family:{font};font-size:13px;line-height:1.6;color:{MUTED};">
              El enlace vence en <strong style="color:#e4e4e7;">{minutes} minutos</strong>
              y solo puede usarse una vez.
            </p>
            <hr style="border:0;border-top:1px solid #27272a;margin:28px 0 20px;">
            <p style="margin:0;font-family:{font};font-size:12px;line-height:1.6;color:#71717a;">
              Si el botón no funciona, copia y pega este enlace en tu navegador:<br>
              <a href="{link}" target="_blank" style="color:{ACCENT};word-break:break-all;">{link}</a>
            </p>
          </td>
        </tr>
        <tr>
          <td align="center" style="padding:24px 16px 0;font-family:{font};font-size:12px;line-height:1.6;color:#71717a;">
            Si no solicitaste este cambio, ignora este mensaje: tu contraseña no cambiará.<br>
            ConVive · Tu espacio. Tu ritmo. Tu gente.
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>
"""


def deliver_reset_email(registro_id: int, to: str, link: str) -> None:
    """Tarea en segundo plano: envia el correo y registra el resultado.

    Nunca lanza excepciones: un fallo de SMTP queda como FALLIDO en REGISTRO_CORREO.
    Sin SMTP_HOST (desarrollo) imprime el enlace en consola.
    """
    estado = "ENVIADO"
    try:
        text, html = reset_email_content(link)
        if not settings.SMTP_HOST:
            print(f"[ConVive] Enlace de recuperacion para {to}: {link}")
        else:
            _send(_build_message(to, RESET_SUBJECT, text, html))
    except Exception:  # noqa: BLE001 - cualquier fallo se registra, no se propaga
        logger.exception("No se pudo enviar el correo de recuperacion (registro %s)", registro_id)
        estado = "FALLIDO"

    with SessionLocal() as db:
        registro = db.get(RegistroCorreo, registro_id)
        if registro is not None:
            registro.estado_envio = estado
            registro.fecha_envio = datetime.utcnow()
            db.commit()


def request_decision_subject(accepted: bool, room_title: str) -> str:
    clean_title = " ".join(room_title.split())
    if accepted:
        subject = f"ConVive · ¡Tu solicitud para «{clean_title}» fue aceptada!"
    else:
        subject = f"ConVive · Actualización sobre tu solicitud para «{clean_title}»"
    return subject[:145]


def request_decision_email_content(
    *,
    accepted: bool,
    tenant_name: str,
    landlord_name: str,
    landlord_email: str,
    landlord_phone: str | None,
    room_title: str,
    room_location: str,
    room_price: float,
    action_url: str,
) -> tuple[str, str]:
    loc_clause = f" ({room_location})" if room_location else ""
    price_txt = f"${room_price:,.0f} MXN/mes"

    if accepted:
        contact_lines = [f"Correo del arrendador: {landlord_email}"]
        if landlord_phone:
            contact_lines.append(f"Teléfono del arrendador: {landlord_phone}")
        contact_block = "\n".join(contact_lines)
        text = (
            f"¡Hola, {tenant_name}!\n\n"
            f"Buenas noticias: {landlord_name} ACEPTÓ tu solicitud para la habitación "
            f"«{room_title}»{loc_clause} ({price_txt}).\n\n"
            f"{contact_block}\n\n"
            "Siguiente paso: el arrendador podrá generar tu contrato desde ConVive. "
            "Cuando el contrato esté activo, recuerda registrar los datos escritos de tu INE "
            "en la sección Contrato para habilitar la descarga del PDF oficial.\n\n"
            f"Revisa tu solicitud aquí:\n{action_url}\n\n"
            "ConVive · Tu espacio. Tu ritmo. Tu gente."
        )
    else:
        text = (
            f"Hola, {tenant_name}.\n\n"
            f"{landlord_name} revisó tu postulación para la habitación «{room_title}»{loc_clause} "
            "y en esta ocasión tu solicitud no fue aceptada.\n\n"
            "Tu perfil sigue activo en ConVive para postularte a otros espacios compatibles "
            "con tu presupuesto y estilo de vida.\n\n"
            f"Explora más habitaciones aquí:\n{action_url}\n\n"
            "ConVive · Tu espacio. Tu ritmo. Tu gente."
        )

    html = _request_decision_html(
        accepted=accepted,
        tenant_name=escape(tenant_name),
        landlord_name=escape(landlord_name),
        landlord_email=escape(landlord_email),
        landlord_phone=escape(landlord_phone) if landlord_phone else None,
        room_title=escape(room_title),
        room_location=escape(room_location),
        price_txt=escape(price_txt),
        action_url=escape(action_url, quote=True),
    )
    return text, html


def _request_decision_html(
    *,
    accepted: bool,
    tenant_name: str,
    landlord_name: str,
    landlord_email: str,
    landlord_phone: str | None,
    room_title: str,
    room_location: str,
    price_txt: str,
    action_url: str,
) -> str:
    """HTML compatible con Gmail para avisar al inquilino la respuesta del arrendador."""
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    top_border = ACCENT if accepted else "#52525b"
    eyebrow = "Solicitud aceptada" if accepted else "Respuesta a tu solicitud"
    eyebrow_color = ACCENT if accepted else "#fda4af"
    preheader = (
        f"¡Buenas noticias! {landlord_name} aceptó tu solicitud para «{room_title}»."
        if accepted
        else f"Hay una actualización sobre tu solicitud para «{room_title}» en ConVive."
    )
    heading = (
        f'¡Buenas noticias, <span style="color:{ACCENT};">{tenant_name}!</span>'
        if accepted
        else f'Hola, <span style="color:{ACCENT};">{tenant_name}.</span>'
    )
    loc_html = f" en <strong style=\"color:#e4e4e7;\">{room_location}</strong>" if room_location else ""
    intro = (
        f'<strong style="color:#ffffff;">{landlord_name}</strong> aceptó tu solicitud para la habitación '
        f'<strong style="color:#ffffff;">«{room_title}»</strong>{loc_html} ({price_txt}).'
        if accepted
        else f'<strong style="color:#ffffff;">{landlord_name}</strong> revisó tu postulación para la habitación '
        f'<strong style="color:#ffffff;">«{room_title}»</strong>{loc_html} y en esta ocasión la solicitud '
        f'fue marcada como <strong style="color:#fda4af;">no aceptada</strong>.'
    )

    if accepted:
        phone_row = (
            f'<tr><td style="padding:6px 0 0;font-family:{font};font-size:13px;color:{MUTED};">'
            f'Teléfono: <strong style="color:#e4e4e7;">{landlord_phone}</strong></td></tr>'
            if landlord_phone
            else ""
        )
        details_box = f"""\
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="margin:22px 0 0;background-color:{BG};border:1px solid #27272a;border-radius:16px;">
              <tr>
                <td style="padding:18px 20px;">
                  <p style="margin:0;font-family:{font};font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:{ACCENT};">
                    Estado: ACEPTADA · Datos de contacto
                  </p>
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:8px;">
                    <tr>
                      <td style="font-family:{font};font-size:13px;color:{MUTED};">
                        Arrendador: <strong style="color:#ffffff;">{landlord_name}</strong>
                      </td>
                    </tr>
                    <tr>
                      <td style="padding:6px 0 0;font-family:{font};font-size:13px;color:{MUTED};">
                        Correo: <a href="mailto:{landlord_email}" style="color:{ACCENT};text-decoration:none;">{landlord_email}</a>
                      </td>
                    </tr>
                    {phone_row}
                  </table>
                  <p style="margin:14px 0 0;font-family:{font};font-size:13px;line-height:1.55;color:{MUTED};">
                    <strong style="color:#e4e4e7;">Siguiente paso:</strong> cuando el arrendador genere tu contrato en la plataforma, acredita los datos escritos de tu INE en la sección <strong style="color:#ffffff;">Contrato</strong> para descargar el PDF oficial.
                  </p>
                </td>
              </tr>
            </table>"""
        cta_label = "Ver mi solicitud"
    else:
        details_box = f"""\
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="margin:22px 0 0;background-color:{BG};border:1px solid #27272a;border-radius:16px;">
              <tr>
                <td style="padding:18px 20px;">
                  <p style="margin:0;font-family:{font};font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#fda4af;">
                    Estado: RECHAZADA
                  </p>
                  <p style="margin:10px 0 0;font-family:{font};font-size:13px;line-height:1.55;color:{MUTED};">
                    Tu perfil sigue activo en ConVive. Te invitamos a revisar otras habitaciones disponibles compatibles con tu ritmo y preferencias.
                  </p>
                </td>
              </tr>
            </table>"""
        cta_label = "Explorar más habitaciones"

    return f"""\
<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>{eyebrow} · ConVive</title>
</head>
<body style="margin:0;padding:0;background-color:{BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">
  {preheader}
</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="background-color:{BG};">
  <tr>
    <td align="center" style="padding:40px 16px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:520px;">
        <tr>
          <td align="left" style="padding:0 8px 24px;font-family:{font};font-size:24px;font-weight:800;letter-spacing:-0.5px;color:#ffffff;">
            Con<span style="color:{ACCENT};">Vive</span>
          </td>
        </tr>
        <tr>
          <td bgcolor="{CARD}" style="background-color:{CARD};border:1px solid #27272a;border-top:3px solid {top_border};border-radius:24px;padding:40px 32px;">
            <p style="margin:0;font-family:{font};font-size:12px;font-weight:600;letter-spacing:1.5px;text-transform:uppercase;color:{eyebrow_color};">
              {eyebrow}
            </p>
            <h1 style="margin:12px 0 0;font-family:{font};font-size:28px;line-height:1.2;font-weight:800;letter-spacing:-0.5px;color:#ffffff;">
              {heading}
            </h1>
            <p style="margin:16px 0 0;font-family:{font};font-size:15px;line-height:1.6;color:{MUTED};">
              {intro}
            </p>
            {details_box}
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:28px 0 0;">
              <tr>
                <td align="center" bgcolor="{ACCENT}" style="background-color:{ACCENT};border-radius:999px;">
                  <a href="{action_url}" target="_blank" style="display:inline-block;padding:14px 32px;font-family:{font};font-size:15px;font-weight:700;color:#0f172a;text-decoration:none;border-radius:999px;">
                    {cta_label}
                  </a>
                </td>
              </tr>
            </table>
            <hr style="border:0;border-top:1px solid #27272a;margin:28px 0 20px;">
            <p style="margin:0;font-family:{font};font-size:12px;line-height:1.6;color:#71717a;">
              Si el botón no funciona, copia y pega este enlace en tu navegador:<br>
              <a href="{action_url}" target="_blank" style="color:{ACCENT};word-break:break-all;">{action_url}</a>
            </p>
          </td>
        </tr>
        <tr>
          <td align="center" style="padding:24px 16px 0;font-family:{font};font-size:12px;line-height:1.6;color:#71717a;">
            Este es un aviso automático sobre tu solicitud en ConVive.<br>
            ConVive · Tu espacio. Tu ritmo. Tu gente.
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>
"""


def deliver_request_decision_email(
    *,
    registro_id: int,
    to: str,
    subject: str,
    accepted: bool,
    tenant_name: str,
    landlord_name: str,
    landlord_email: str,
    landlord_phone: str | None,
    room_title: str,
    room_location: str,
    room_price: float,
    action_url: str,
) -> None:
    """Tarea en segundo plano: notifica al inquilino por correo la respuesta a su solicitud."""
    estado = "ENVIADO"
    try:
        text, html = request_decision_email_content(
            accepted=accepted,
            tenant_name=tenant_name,
            landlord_name=landlord_name,
            landlord_email=landlord_email,
            landlord_phone=landlord_phone,
            room_title=room_title,
            room_location=room_location,
            room_price=room_price,
            action_url=action_url,
        )
        if not settings.SMTP_HOST:
            decision_label = "ACEPTADA" if accepted else "RECHAZADA"
            print(f"[ConVive] Aviso de solicitud {decision_label} para {to} ({room_title}) -> {action_url}")
        else:
            _send(_build_message(to, subject, text, html))
    except Exception:  # noqa: BLE001 - cualquier fallo de SMTP se registra en BD sin romper la respuesta HTTP
        logger.exception("No se pudo enviar correo de estado de solicitud (registro %s)", registro_id)
        estado = "FALLIDO"

    with SessionLocal() as db:
        registro = db.get(RegistroCorreo, registro_id)
        if registro is not None:
            registro.estado_envio = estado
            registro.fecha_envio = datetime.utcnow()
            db.commit()


def new_application_subject(tenant_name: str, room_title: str) -> str:
    clean_title = " ".join(room_title.split())
    clean_tenant = " ".join(tenant_name.split())
    return f"ConVive · Nueva solicitud de {clean_tenant} para «{clean_title}»"[:145]


def _card_email_html(
    *,
    eyebrow: str,
    eyebrow_color: str,
    top_border: str,
    preheader: str,
    heading_html: str,
    intro_html: str,
    details_html: str,
    cta_label: str,
    action_url: str,
    footer_note: str,
) -> str:
    """Plantilla base HTML oscura con acento lima compatible con Gmail."""
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    return f"""\
<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>{escape(eyebrow)} · ConVive</title>
</head>
<body style="margin:0;padding:0;background-color:{BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">
  {escape(preheader)}
</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="background-color:{BG};">
  <tr>
    <td align="center" style="padding:40px 16px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:520px;">
        <tr>
          <td align="left" style="padding:0 8px 24px;font-family:{font};font-size:24px;font-weight:800;letter-spacing:-0.5px;color:#ffffff;">
            Con<span style="color:{ACCENT};">Vive</span>
          </td>
        </tr>
        <tr>
          <td bgcolor="{CARD}" style="background-color:{CARD};border:1px solid #27272a;border-top:3px solid {top_border};border-radius:24px;padding:40px 32px;">
            <p style="margin:0;font-family:{font};font-size:12px;font-weight:600;letter-spacing:1.5px;text-transform:uppercase;color:{eyebrow_color};">
              {escape(eyebrow)}
            </p>
            <h1 style="margin:12px 0 0;font-family:{font};font-size:28px;line-height:1.2;font-weight:800;letter-spacing:-0.5px;color:#ffffff;">
              {heading_html}
            </h1>
            <p style="margin:16px 0 0;font-family:{font};font-size:15px;line-height:1.6;color:{MUTED};">
              {intro_html}
            </p>
            {details_html}
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:28px 0 0;">
              <tr>
                <td align="center" bgcolor="{ACCENT}" style="background-color:{ACCENT};border-radius:999px;">
                  <a href="{action_url}" target="_blank" style="display:inline-block;padding:14px 32px;font-family:{font};font-size:15px;font-weight:700;color:#0f172a;text-decoration:none;border-radius:999px;">
                    {escape(cta_label)}
                  </a>
                </td>
              </tr>
            </table>
            <hr style="border:0;border-top:1px solid #27272a;margin:28px 0 20px;">
            <p style="margin:0;font-family:{font};font-size:12px;line-height:1.6;color:#71717a;">
              Si el botón no funciona, copia y pega este enlace en tu navegador:<br>
              <a href="{action_url}" target="_blank" style="color:{ACCENT};word-break:break-all;">{action_url}</a>
            </p>
          </td>
        </tr>
        <tr>
          <td align="center" style="padding:24px 16px 0;font-family:{font};font-size:12px;line-height:1.6;color:#71717a;">
            {escape(footer_note)}<br>
            ConVive · Tu espacio. Tu ritmo. Tu gente.
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>
"""


def deliver_new_application_email(
    *,
    registro_id: int,
    to: str,
    subject: str,
    landlord_name: str,
    tenant_name: str,
    room_title: str,
    room_price: float,
    compatibility: float | None,
    message: str | None,
    action_url: str,
) -> None:
    """Tarea en segundo plano: avisa al arrendador que recibió una nueva postulación."""
    estado = "ENVIADO"
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    try:
        price_txt = f"${room_price:,.0f} MXN/mes"
        compat_txt = f"{compatibility:.1f}%" if compatibility is not None else "Por revisar"
        msg_txt = f"\nMensaje del candidato:\n«{message}»\n" if message else ""

        text = (
            f"¡Hola, {landlord_name}!\n\n"
            f"{tenant_name} se postuló para tu habitación «{room_title}» ({price_txt}).\n"
            f"Compatibilidad estimada: {compat_txt}.{msg_txt}\n"
            f"Revisa su perfil y responde a la solicitud aquí:\n{action_url}\n\n"
            "ConVive · Tu espacio. Tu ritmo. Tu gente."
        )

        msg_row = (
            f'<p style="margin:12px 0 0;font-family:{font};font-size:13px;font-style:italic;line-height:1.55;color:#e4e4e7;">'
            f'“{escape(message)}”</p>'
            if message
            else ""
        )
        details_html = f"""\
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="margin:22px 0 0;background-color:{BG};border:1px solid #27272a;border-radius:16px;">
              <tr>
                <td style="padding:18px 20px;">
                  <p style="margin:0;font-family:{font};font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:{ACCENT};">
                    Compatibilidad: {escape(compat_txt)}
                  </p>
                  <p style="margin:8px 0 0;font-family:{font};font-size:13px;color:{MUTED};">
                    Candidato: <strong style="color:#ffffff;">{escape(tenant_name)}</strong>
                  </p>
                  <p style="margin:6px 0 0;font-family:{font};font-size:13px;color:{MUTED};">
                    Habitación: <strong style="color:#e4e4e7;">{escape(room_title)}</strong> ({escape(price_txt)})
                  </p>
                  {msg_row}
                </td>
              </tr>
            </table>"""

        html = _card_email_html(
            eyebrow="Nueva postulación recibida",
            eyebrow_color=ACCENT,
            top_border=ACCENT,
            preheader=f"{tenant_name} se postuló a tu habitación «{room_title}» ({compat_txt} compatible).",
            heading_html=f'Tienes un nuevo candidato, <span style="color:{ACCENT};">{escape(landlord_name)}.</span>',
            intro_html=(
                f'<strong style="color:#ffffff;">{escape(tenant_name)}</strong> envió una solicitud '
                f'para tu habitación <strong style="color:#ffffff;">«{escape(room_title)}»</strong>.'
            ),
            details_html=details_html,
            cta_label="Revisar candidato",
            action_url=escape(action_url, quote=True),
            footer_note="Recibes este aviso porque tienes una habitación publicada en ConVive.",
        )

        if not settings.SMTP_HOST:
            print(f"[ConVive] Nueva solicitud de {tenant_name} para {to} ({room_title}) -> {action_url}")
        else:
            _send(_build_message(to, subject, text, html))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo enviar correo de nueva solicitud (registro %s)", registro_id)
        estado = "FALLIDO"

    with SessionLocal() as db:
        registro = db.get(RegistroCorreo, registro_id)
        if registro is not None:
            registro.estado_envio = estado
            registro.fecha_envio = datetime.utcnow()
            db.commit()


def contract_created_subject(room_title: str) -> str:
    clean_title = " ".join(room_title.split())
    return f"ConVive · Tu contrato para «{clean_title}» ya está registrado"[:145]


def deliver_contract_created_email(
    *,
    registro_id: int,
    to: str,
    subject: str,
    tenant_name: str,
    landlord_name: str,
    room_title: str,
    pago_mes: float,
    deposito: float,
    dia_pago: int,
    fecha_inicio: str,
    fecha_fin: str,
    meses_vigencia: int,
    action_url: str,
) -> None:
    """Tarea en segundo plano: avisa al inquilino que su contrato fue creado y debe acreditar su INE."""
    estado = "ENVIADO"
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    try:
        renta_txt = f"${pago_mes:,.0f} MXN/mes"
        dep_txt = f"${deposito:,.0f} MXN"
        meses_txt = f"{meses_vigencia} {'mes' if meses_vigencia == 1 else 'meses'}"

        text = (
            f"¡Hola, {tenant_name}!\n\n"
            f"{landlord_name} registró tu contrato de arrendamiento en ConVive para la habitación «{room_title}».\n\n"
            f"- Vigencia: {fecha_inicio} al {fecha_fin} ({meses_txt})\n"
            f"- Renta mensual: {renta_txt} (día {dia_pago} de cada mes)\n"
            f"- Depósito en garantía: {dep_txt}\n\n"
            "IMPORTANTE: Para habilitar la descarga del contrato oficial en PDF, es obligatorio que "
            "ambas partes acrediten los datos escritos de su credencial INE (Clave de Elector, CURP y Domicilio) "
            "desde la sección Contrato.\n\n"
            f"Entra a tu contrato aquí:\n{action_url}\n\n"
            "ConVive · Tu espacio. Tu ritmo. Tu gente."
        )

        details_html = f"""\
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="margin:22px 0 0;background-color:{BG};border:1px solid #27272a;border-radius:16px;">
              <tr>
                <td style="padding:18px 20px;">
                  <p style="margin:0;font-family:{font};font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:{ACCENT};">
                    Condiciones registradas
                  </p>
                  <p style="margin:8px 0 0;font-family:{font};font-size:13px;color:{MUTED};">
                    Vigencia: <strong style="color:#ffffff;">{escape(fecha_inicio)} — {escape(fecha_fin)} ({escape(meses_txt)})</strong>
                  </p>
                  <p style="margin:6px 0 0;font-family:{font};font-size:13px;color:{MUTED};">
                    Renta mensual: <strong style="color:#ffffff;">{escape(renta_txt)}</strong> · Cobro día {dia_pago}
                  </p>
                  <p style="margin:6px 0 0;font-family:{font};font-size:13px;color:{MUTED};">
                    Depósito: <strong style="color:#e4e4e7;">{escape(dep_txt)}</strong>
                  </p>
                  <p style="margin:14px 0 0;font-family:{font};font-size:13px;line-height:1.55;color:{MUTED};">
                    <strong style="color:{ACCENT};">Acción requerida:</strong> acredita los datos escritos de tu INE (<strong style="color:#e4e4e7;">Clave de Elector, CURP y Domicilio</strong>) en la sección <strong style="color:#ffffff;">Contrato</strong> para habilitar la descarga del PDF oficial junto con tu arrendador.
                  </p>
                </td>
              </tr>
            </table>"""

        html = _card_email_html(
            eyebrow="Contrato registrado",
            eyebrow_color=ACCENT,
            top_border=ACCENT,
            preheader=f"{landlord_name} registró tu contrato para «{room_title}». Acredita tu INE para descargar el PDF.",
            heading_html=f'Tu contrato está listo, <span style="color:{ACCENT};">{escape(tenant_name)}.</span>',
            intro_html=(
                f'<strong style="color:#ffffff;">{escape(landlord_name)}</strong> formalizó el acuerdo de arrendamiento '
                f'para la habitación <strong style="color:#ffffff;">«{escape(room_title)}»</strong>.'
            ),
            details_html=details_html,
            cta_label="Ir a mi contrato y acreditar INE",
            action_url=escape(action_url, quote=True),
            footer_note="Este es un aviso automático sobre tu contrato activo en ConVive.",
        )

        if not settings.SMTP_HOST:
            print(f"[ConVive] Contrato registrado para {to} ({room_title}) -> {action_url}")
        else:
            _send(_build_message(to, subject, text, html))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo enviar correo de contrato creado (registro %s)", registro_id)
        estado = "FALLIDO"

    with SessionLocal() as db:
        registro = db.get(RegistroCorreo, registro_id)
        if registro is not None:
            registro.estado_envio = estado
            registro.fecha_envio = datetime.utcnow()
            db.commit()
