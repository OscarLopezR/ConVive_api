"""Generación y almacenamiento privado de documentos PDF de contratos.

Los PDFs contienen datos personales (dirección completa, montos y partes), por lo que nunca se
sirven en una carpeta pública. Se almacenan en `PRIVATE_DOCS_DIR` y solo se entregan desde un
endpoint autenticado que comprueba que el solicitante es parte del contrato.
"""
import textwrap
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

from .config import settings


def private_docs_root() -> Path:
    root = Path(settings.PRIVATE_DOCS_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _pdf_escape(text: str) -> bytes:
    """Escapa paréntesis y barras y codifica en cp1252 (WinAnsiEncoding de PDF estándar)."""
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return safe.encode("cp1252", errors="replace")


def build_contract_pdf(
    *,
    contrato_id: int,
    arrendador_nombre: str,
    arrendador_email: str,
    inquilino_nombre: str,
    inquilino_email: str,
    habitacion_titulo: str,
    direccion: str,
    servicios: list[str],
    reglas: str | None,
    pago_mes: Decimal,
    deposito: Decimal,
    fecha_inicio: date,
    fecha_fin: date,
    estado: str,
) -> bytes:
    """Construye un archivo PDF 1.4 limpio (tamaño Carta) sin dependencias externas."""
    lines: list[tuple[str, int, str]] = []  # (font, size, text)

    def heading(txt: str) -> None:
        lines.append(("F2", 12, txt))

    def body(txt: str) -> None:
        for wrapped in textwrap.wrap(txt, width=84) or [""]:
            lines.append(("F1", 10, wrapped))

    def blank() -> None:
        lines.append(("F1", 6, ""))

    lines.append(("F2", 18, "ConVive - Contrato de Arrendamiento de Habitacion"))
    lines.append(("F1", 10, f"Folio de acuerdo #{contrato_id}  |  Estado: {estado}"))
    blank()
    lines.append(("F1", 10, "-" * 86))
    blank()

    heading("1. PARTES DEL ACUERDO")
    body(f"Arrendador(a): {arrendador_nombre} ({arrendador_email})")
    body(f"Inquilino(a): {inquilino_nombre} ({inquilino_email})")
    blank()

    heading("2. ESPACIO ARRENDADO")
    body(f"Habitacion: {habitacion_titulo}")
    body(f"Ubicacion: {direccion}")
    body(f"Servicios incluidos: {', '.join(servicios) if servicios else 'Segun acuerdo entre las partes'}")
    blank()

    heading("3. CONDICIONES ECONOMICAS Y VIGENCIA")
    body(f"Renta mensual: ${float(pago_mes):,.2f} MXN")
    body(f"Deposito en garantia: ${float(deposito):,.2f} MXN")
    body(f"Vigencia: del {fecha_inicio.isoformat()} al {fecha_fin.isoformat()}")
    blank()

    heading("4. REGLAS DE CONVIVENCIA")
    if reglas and reglas.strip():
        for rule in reglas.replace("\r", "").split("\n"):
            if rule.strip():
                body(f"- {rule.strip()}")
    else:
        body("Respeto mutuo de horarios, limpieza de areas comunes y cuidado del inmueble.")
    blank()

    heading("5. ACEPTACION")
    body(
        "Ambas partes manifiestan su conformidad con los terminos registrados en la plataforma "
        "ConVive para el uso habitacional del espacio descrito durante el periodo estipulado."
    )
    blank()
    blank()
    body("_______________________________          _______________________________")
    body(f"Firma Arrendador: {arrendador_nombre[:22]:<22}   Firma Inquilino: {inquilino_nombre[:22]}")

    # Construcción del stream de contenido en una página Carta (612 x 792 pt).
    stream_parts: list[bytes] = [b"BT\n"]
    y = 742
    for font, size, txt in lines:
        if y < 60:
            break
        line_height = size + 5
        stream_parts.append(
            f"/{font} {size} Tf\n1 0 0 1 54 {y} Tm\n(".encode("ascii")
            + _pdf_escape(txt)
            + b") Tj\n"
        )
        y -= line_height
    stream_parts.append(b"ET\n")
    content = b"".join(stream_parts)

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream",
    ]

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def save_private_pdf(pdf_bytes: bytes, contrato_id: int) -> str:
    """Guarda el PDF en la carpeta privada y devuelve la ruta relativa almacenada en BD."""
    folder = private_docs_root() / f"contratos/{contrato_id}"
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"contrato_{contrato_id}_{uuid.uuid4().hex[:10]}.pdf"
    (folder / filename).write_bytes(pdf_bytes)
    return f"contratos/{contrato_id}/{filename}"


def resolve_private_pdf(rel_path: str) -> Path | None:
    """Resuelve una ruta relativa dentro de PRIVATE_DOCS_DIR evitando path traversal."""
    root = private_docs_root()
    candidate = (root / rel_path.lstrip("/")).resolve()
    if root in candidate.parents and candidate.is_file():
        return candidate
    return None
