"""Generación multipágina justificada de contratos legales y expediente privado de INE.

Mantiene intacto el esquema de 14 tablas en YugabyteDB:
- Los datos escritos de acreditación INE (Clave de Elector, CURP y domicilio) de ambos ciudadanos,
  el día de cobro mensual y testigos se resguardan en JSON privado dentro de `PRIVATE_DOCS_DIR` y se
  registran en `DOCUMENTO_PDF`.
- El contrato solo puede descargarse cuando AMBAS partes han acreditado sus datos de INE.
- El motor PDF 1.4 calcula anchos tipográficos reales de Helvetica / Helvetica-Bold para justificar
  párrafos con negritas intercaladas y centrar los bloques de firma en dos columnas.
"""
import calendar
import json
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from .config import settings

MESES_ES = (
    "",
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
)


@dataclass
class CitizenIneData:
    clave_elector: str = ""
    curp: str = ""
    domicilio: str = ""
    verificado: bool = False
    fecha_verificacion: str | None = None


@dataclass
class ContractLegalExtras:
    dia_pago: int = 5
    testigo_1: str = ""
    testigo_2: str = ""
    arrendador_ine: CitizenIneData | None = None
    inquilino_ine: CitizenIneData | None = None


def private_docs_root() -> Path:
    root = Path(settings.PRIVATE_DOCS_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# Persistencia privada de expediente legal e INE escrito (sin alterar la BD)
# ---------------------------------------------------------------------------


def _user_ine_json_path(user_id: int) -> Path:
    folder = private_docs_root() / f"identidad/{user_id}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "datos_ine.json"


def _contract_extras_path(contrato_id: int) -> Path:
    folder = private_docs_root() / f"contratos/{contrato_id}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "expediente.json"


def load_user_ine(user_id: int) -> CitizenIneData:
    path = _user_ine_json_path(user_id)
    if not path.is_file():
        return CitizenIneData()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        clave = str(raw.get("clave_elector", "")).strip()
        dom = str(raw.get("domicilio", "")).strip()
        return CitizenIneData(
            clave_elector=clave,
            curp=str(raw.get("curp", "")).strip(),
            domicilio=dom,
            verificado=bool(raw.get("verificado", False) and clave and dom),
            fecha_verificacion=raw.get("fecha_verificacion"),
        )
    except Exception:
        return CitizenIneData()


def save_user_ine(user_id: int, data: CitizenIneData) -> None:
    _user_ine_json_path(user_id).write_text(
        json.dumps(asdict(data), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_contract_extras(
    contrato_id: int,
    default_dia_pago: int = 5,
    landlord_id: int | None = None,
    tenant_id: int | None = None,
) -> ContractLegalExtras:
    path = _contract_extras_path(contrato_id)
    raw: dict = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}

    def _parse_ine(sub: dict | None, fallback_user_id: int | None) -> CitizenIneData:
        if sub and sub.get("verificado") and sub.get("clave_elector") and sub.get("domicilio"):
            return CitizenIneData(
                clave_elector=str(sub.get("clave_elector", "")).strip(),
                curp=str(sub.get("curp", "")).strip(),
                domicilio=str(sub.get("domicilio", "")).strip(),
                verificado=True,
                fecha_verificacion=sub.get("fecha_verificacion"),
            )
        if fallback_user_id is not None:
            return load_user_ine(fallback_user_id)
        return CitizenIneData()

    dia = int(raw.get("dia_pago") or default_dia_pago)
    dia = max(1, min(28, dia))

    return ContractLegalExtras(
        dia_pago=dia,
        testigo_1=str(raw.get("testigo_1", "")),
        testigo_2=str(raw.get("testigo_2", "")),
        arrendador_ine=_parse_ine(raw.get("arrendador_ine"), landlord_id),
        inquilino_ine=_parse_ine(raw.get("inquilino_ine"), tenant_id),
    )


def save_contract_extras(contrato_id: int, extras: ContractLegalExtras) -> None:
    payload = {
        "dia_pago": max(1, min(28, extras.dia_pago)),
        "testigo_1": extras.testigo_1,
        "testigo_2": extras.testigo_2,
        "arrendador_ine": asdict(extras.arrendador_ine or CitizenIneData()),
        "inquilino_ine": asdict(extras.inquilino_ine or CitizenIneData()),
    }
    _contract_extras_path(contrato_id).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def save_private_ine_record(data: CitizenIneData, contrato_id: int, role: str) -> str:
    """Guarda constancia privada JSON de los datos escritos del INE para registrar en DOCUMENTO_PDF."""
    folder = private_docs_root() / f"contratos/{contrato_id}"
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"ine_{role}.json"
    (folder / filename).write_text(
        json.dumps(asdict(data), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return f"contratos/{contrato_id}/{filename}"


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


# ---------------------------------------------------------------------------
# Conversión de montos a letra (pesos mexicanos) y calendario exacto de meses
# ---------------------------------------------------------------------------

_UNIDADES = (
    "",
    "UN",
    "DOS",
    "TRES",
    "CUATRO",
    "CINCO",
    "SEIS",
    "SIETE",
    "OCHO",
    "NUEVE",
    "DIEZ",
    "ONCE",
    "DOCE",
    "TRECE",
    "CATORCE",
    "QUINCE",
    "DIECISÉIS",
    "DIECISIETE",
    "DIECIOCHO",
    "DIECINUEVE",
    "VEINTE",
    "VEINTIÚN",
    "VEINTIDÓS",
    "VEINTITRÉS",
    "VEINTICUATRO",
    "VEINTICINCO",
    "VEINTISÉIS",
    "VEINTISIETE",
    "VEINTIOCHO",
    "VEINTINUEVE",
)

_DECENAS = (
    "",
    "DIEZ",
    "VEINTE",
    "TREINTA",
    "CUARENTA",
    "CINCUENTA",
    "SESENTA",
    "SETENTA",
    "OCHENTA",
    "NOVENTA",
)

_CENTENAS = (
    "",
    "CIENTO",
    "DOSCIENTOS",
    "TRESCIENTOS",
    "CUATROCIENTOS",
    "QUINIENTOS",
    "SEISCIENTOS",
    "SETECIENTOS",
    "OCHOCIENTOS",
    "NOVECIENTOS",
)


def _three_digits_to_words(n: int) -> str:
    if n == 0:
        return ""
    if n == 100:
        return "CIEN"
    c, rem = divmod(n, 100)
    parts: list[str] = []
    if c:
        parts.append(_CENTENAS[c])
    if rem < 30:
        if rem:
            parts.append(_UNIDADES[rem])
    else:
        d, u = divmod(rem, 10)
        parts.append(_DECENAS[d] if u == 0 else f"{_DECENAS[d]} Y {_UNIDADES[u]}")
    return " ".join(parts)


def _integer_to_words(n: int) -> str:
    if n == 0:
        return "CERO"
    millions, rem = divmod(n, 1_000_000)
    thousands, units = divmod(rem, 1_000)
    chunks: list[str] = []
    if millions == 1:
        chunks.append("UN MILLÓN")
    elif millions > 1:
        chunks.append(f"{_three_digits_to_words(millions)} MILLONES")
    if thousands == 1:
        chunks.append("MIL")
    elif thousands > 1:
        chunks.append(f"{_three_digits_to_words(thousands)} MIL")
    if units:
        chunks.append(_three_digits_to_words(units))
    return " ".join(chunks)


def amount_to_mxn_words(amount: Decimal | float) -> str:
    quant = Decimal(str(amount)).quantize(Decimal("0.01"))
    whole = int(quant)
    cents = int((quant - Decimal(whole)) * 100)
    noun = "PESO" if whole == 1 else "PESOS"
    return f"{_integer_to_words(whole)} {noun} {cents:02d}/100 M.N."


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = (year * 12 + (month - 1)) + delta
    y, m0 = divmod(idx, 12)
    return y, m0 + 1


def contract_months_count(fecha_inicio: date, fecha_fin: date) -> int:
    """Calcula las mensualidades exactas entre fecha_inicio y fecha_fin (ej. 6 meses -> 6)."""
    months = (fecha_fin.year - fecha_inicio.year) * 12 + (fecha_fin.month - fecha_inicio.month)
    day_diff = fecha_fin.day - fecha_inicio.day
    if months <= 0:
        return 1
    if day_diff >= 25:
        months += 1
    elif day_diff < -15 and months > 1:
        months -= 1
    return max(1, months)


def build_payment_schedule(fecha_inicio: date, fecha_fin: date, dia_pago: int) -> list[date]:
    """Genera exactamente N fechas de pago mensual correspondientes a los N meses del contrato."""
    total_months = contract_months_count(fecha_inicio, fecha_fin)
    start_offset = 0 if fecha_inicio.day <= dia_pago else 1
    dates: list[date] = []
    for i in range(total_months):
        y, m = _add_months(fecha_inicio.year, fecha_inicio.month, start_offset + i)
        last_day = calendar.monthrange(y, m)[1]
        d = min(max(1, dia_pago), last_day)
        dates.append(date(y, m, d))
    return dates


def _spanish_date(d: date) -> str:
    return f"{d.day:02d} de {MESES_ES[d.month]} del {d.year}"


# ---------------------------------------------------------------------------
# Métricas tipográficas AFM (milésimas de em) para Helvetica y Helvetica-Bold
# ---------------------------------------------------------------------------

_HELV_WIDTHS: dict[str, int] = {
    " ": 278, "!": 278, '"': 355, "#": 556, "$": 556, "%": 889, "&": 667, "'": 191,
    "(": 333, ")": 333, "*": 389, "+": 584, ",": 278, "-": 333, ".": 278, "/": 278,
    "0": 556, "1": 556, "2": 556, "3": 556, "4": 556, "5": 556, "6": 556, "7": 556,
    "8": 556, "9": 556, ":": 278, ";": 278, "<": 584, "=": 584, ">": 584, "?": 556,
    "@": 1015, "A": 667, "B": 667, "C": 722, "D": 722, "E": 667, "F": 611, "G": 778,
    "H": 722, "I": 278, "J": 500, "K": 667, "L": 556, "M": 833, "N": 722, "O": 778,
    "P": 667, "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722, "V": 667, "W": 944,
    "X": 667, "Y": 667, "Z": 611, "[": 278, "\\": 278, "]": 278, "_": 556,
    "a": 556, "b": 556, "c": 500, "d": 556, "e": 556, "f": 278, "g": 556, "h": 556,
    "i": 222, "j": 222, "k": 500, "l": 222, "m": 833, "n": 556, "o": 556, "p": 556,
    "q": 556, "r": 333, "s": 500, "t": 278, "u": 556, "v": 500, "w": 722, "x": 500,
    "y": 500, "z": 500,
    "Á": 667, "É": 667, "Í": 278, "Ó": 778, "Ú": 722, "Ü": 722, "Ñ": 722,
    "á": 556, "é": 556, "í": 278, "ó": 556, "ú": 556, "ü": 556, "ñ": 556,
    "¿": 611, "¡": 333, "•": 350, "–": 556, "—": 1000, "²": 333,
}

_HELV_BOLD_WIDTHS: dict[str, int] = {
    " ": 278, "!": 333, '"': 474, "#": 556, "$": 556, "%": 889, "&": 722, "'": 238,
    "(": 333, ")": 333, "*": 389, "+": 584, ",": 278, "-": 333, ".": 278, "/": 278,
    "0": 556, "1": 556, "2": 556, "3": 556, "4": 556, "5": 556, "6": 556, "7": 556,
    "8": 556, "9": 556, ":": 333, ";": 333, "<": 584, "=": 584, ">": 584, "?": 611,
    "@": 975, "A": 722, "B": 722, "C": 722, "D": 722, "E": 667, "F": 611, "G": 778,
    "H": 722, "I": 278, "J": 556, "K": 722, "L": 611, "M": 833, "N": 722, "O": 778,
    "P": 667, "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722, "V": 667, "W": 944,
    "X": 667, "Y": 667, "Z": 611, "[": 333, "\\": 278, "]": 333, "_": 556,
    "a": 556, "b": 611, "c": 556, "d": 611, "e": 556, "f": 333, "g": 611, "h": 611,
    "i": 278, "j": 278, "k": 556, "l": 278, "m": 889, "n": 611, "o": 611, "p": 611,
    "q": 611, "r": 389, "s": 556, "t": 333, "u": 611, "v": 556, "w": 778, "x": 556,
    "y": 556, "z": 500,
    "Á": 722, "É": 667, "Í": 278, "Ó": 778, "Ú": 722, "Ü": 722, "Ñ": 722,
    "á": 556, "é": 556, "í": 278, "ó": 611, "ú": 611, "ü": 611, "ñ": 611,
    "¿": 611, "¡": 333, "•": 350, "–": 556, "—": 1000, "²": 333,
}


def _word_width(text: str, size: float, bold: bool) -> float:
    table = _HELV_BOLD_WIDTHS if bold else _HELV_WIDTHS
    total = sum(table.get(ch, 556) for ch in text)
    return (total / 1000.0) * size


def _pdf_escape(text: str) -> bytes:
    safe = (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("“", '"')
        .replace("”", '"')
    )
    # cp1252 (WinAnsiEncoding) incluye • (0x95), – (0x96), — (0x97), ² (0xB2) y todos los acentos.
    return safe.encode("cp1252", errors="replace")


@dataclass
class _WordToken:
    text: str
    bold: bool


def _tokenize_with_bold_phrases(text: str, bold_phrases: list[str]) -> list[_WordToken]:
    """Divide un párrafo en palabras marcando en negrita cada aparición de las frases indicadas."""
    ordered = sorted({p for p in bold_phrases if p}, key=len, reverse=True)
    if not ordered:
        return [_WordToken(w, False) for w in text.split()]

    pattern = re.compile("(" + "|".join(re.escape(p) for p in ordered) + ")")
    tokens: list[_WordToken] = []
    for part in pattern.split(text):
        if not part:
            continue
        is_bold = part in ordered
        for w in part.split():
            tokens.append(_WordToken(w, is_bold))
    return tokens


# Elementos de página de alto nivel
@dataclass
class _RenderOp:
    kind: str  # 'words' | 'rule' | 'spacer'
    height: float
    keep_with_next: bool = False
    # Para 'words': lista de (font, size, x, text)
    words: list[tuple[str, float, float, str]] | None = None
    # Para 'rule': línea horizontal (x1, x2)
    rule_x: tuple[float, float] | None = None


def _layout_paragraph_ops(
    text: str,
    bold_phrases: list[str],
    *,
    margin_left: float,
    max_width: float,
    font_size: float = 10.5,
    line_height: float = 15.5,
    justify: bool = True,
    keep_first_with_next: bool = False,
) -> list[_RenderOp]:
    tokens = _tokenize_with_bold_phrases(text, bold_phrases)
    if not tokens:
        return [_RenderOp(kind="spacer", height=line_height)]

    space_w = _word_width(" ", font_size, False)
    wrapped_lines: list[list[_WordToken]] = []
    cur_line: list[_WordToken] = []
    cur_w = 0.0

    for tok in tokens:
        w = _word_width(tok.text, font_size, tok.bold)
        extra = w if not cur_line else (space_w + w)
        if cur_line and (cur_w + extra) > max_width:
            wrapped_lines.append(cur_line)
            cur_line = [tok]
            cur_w = w
        else:
            cur_line.append(tok)
            cur_w += extra
    if cur_line:
        wrapped_lines.append(cur_line)

    ops: list[_RenderOp] = []
    total_lines = len(wrapped_lines)
    for idx, line_tokens in enumerate(wrapped_lines):
        is_last = idx == total_lines - 1
        words_w = sum(_word_width(t.text, font_size, t.bold) for t in line_tokens)
        gaps = len(line_tokens) - 1

        if justify and not is_last and gaps > 0:
            gap_w = (max_width - words_w) / gaps
            # Evitar espacios exagerados si hubiera una línea atípica muy corta
            if gap_w > space_w * 4.0:
                gap_w = space_w
        else:
            gap_w = space_w

        positioned: list[tuple[str, float, float, str]] = []
        x = margin_left
        for t in line_tokens:
            font = "F2" if t.bold else "F1"
            positioned.append((font, font_size, x, t.text))
            x += _word_width(t.text, font_size, t.bold) + gap_w

        ops.append(
            _RenderOp(
                kind="words",
                height=line_height,
                keep_with_next=(idx == 0 and total_lines > 1) or (keep_first_with_next and idx == 0),
                words=positioned,
            )
        )
    return ops


def _centered_line_op(
    text: str,
    *,
    center_x: float,
    font_size: float,
    bold: bool = True,
    line_height: float = 16.0,
    keep_with_next: bool = False,
) -> _RenderOp:
    w = _word_width(text, font_size, bold)
    x = center_x - (w / 2.0)
    return _RenderOp(
        kind="words",
        height=line_height,
        keep_with_next=keep_with_next,
        words=[("F2" if bold else "F1", font_size, x, text)],
    )


def _dual_centered_text_ops(
    left_text: str,
    right_text: str,
    *,
    left_center_x: float,
    right_center_x: float,
    col_max_width: float,
    font_size: float = 9.5,
    bold: bool = True,
    line_height: float = 13.5,
    keep_with_next: bool = False,
) -> list[_RenderOp]:
    """Envuelve y centra dos textos en paralelo (ej. nombres largos bajo dos líneas de firma)."""

    def _wrap_col(txt: str) -> list[str]:
        words = txt.split()
        if not words:
            return []
        out_lines: list[str] = []
        cur = words[0]
        for w in words[1:]:
            cand = f"{cur} {w}"
            if _word_width(cand, font_size, bold) <= col_max_width:
                cur = cand
            else:
                out_lines.append(cur)
                cur = w
        out_lines.append(cur)
        return out_lines

    l_lines = _wrap_col(left_text)
    r_lines = _wrap_col(right_text)
    rows = max(len(l_lines), len(r_lines), 1)
    ops: list[_RenderOp] = []
    font = "F2" if bold else "F1"

    for r in range(rows):
        words: list[tuple[str, float, float, str]] = []
        if r < len(l_lines):
            lt = l_lines[r]
            lx = left_center_x - (_word_width(lt, font_size, bold) / 2.0)
            words.append((font, font_size, lx, lt))
        if r < len(r_lines):
            rt = r_lines[r]
            rx = right_center_x - (_word_width(rt, font_size, bold) / 2.0)
            words.append((font, font_size, rx, rt))
        ops.append(
            _RenderOp(
                kind="words",
                height=line_height,
                keep_with_next=keep_with_next or (r < rows - 1),
                words=words,
            )
        )
    return ops


def _render_ops_to_pdf(ops: list[_RenderOp]) -> bytes:
    page_w, page_h = 612, 792  # Carta
    top_y = 726.0
    bottom_y = 64.0

    # Paginación respetando grupos keep_with_next
    pages: list[list[tuple[_RenderOp, float]]] = []
    current: list[tuple[_RenderOp, float]] = []
    y = top_y

    i = 0
    while i < len(ops):
        needed = ops[i].height
        j = i
        while j < len(ops) and ops[j].keep_with_next:
            j += 1
            if j < len(ops):
                needed += ops[j].height

        if y - needed < bottom_y and current:
            pages.append(current)
            current = []
            y = top_y

        op = ops[i]
        current.append((op, y))
        y -= op.height
        i += 1

    if current or not pages:
        pages.append(current)

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
    ]

    page_obj_ids: list[int] = []
    total_pages = len(pages)

    for idx, page_items in enumerate(pages, start=1):
        chunks: list[bytes] = []
        # Primero líneas gráficas (firmas)
        for op, py in page_items:
            if op.kind == "rule" and op.rule_x:
                x1, x2 = op.rule_x
                chunks.append(f"0.75 w {x1:.1f} {py:.1f} m {x2:.1f} {py:.1f} l S\n".encode("ascii"))

        # Luego bloques de texto
        chunks.append(b"BT\n")
        for op, py in page_items:
            if op.kind == "words" and op.words:
                for font, size, x, txt in op.words:
                    chunks.append(
                        f"/{font} {size:.1f} Tf 1 0 0 1 {x:.2f} {py:.2f} Tm (".encode("ascii")
                        + _pdf_escape(txt)
                        + b") Tj\n"
                    )

        if total_pages > 1:
            pnum = f"Página {idx} de {total_pages}"
            pw = _word_width(pnum, 8.5, False)
            px = (page_w - pw) / 2.0
            chunks.append(
                f"/F1 8.5 Tf 1 0 0 1 {px:.2f} 36.00 Tm (".encode("ascii")
                + _pdf_escape(pnum)
                + b") Tj\n"
            )
        chunks.append(b"ET\n")
        stream_data = b"".join(chunks)

        page_id = len(objects) + 1
        content_id = page_id + 1
        page_obj_ids.append(page_id)

        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
        content_obj = (
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"endstream"
        )
        objects.append(page_dict)
        objects.append(content_obj)

    kids_ref = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects[1] = f"<< /Type /Pages /Kids [{kids_ref}] /Count {len(page_obj_ids)} >>".encode(
        "ascii"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_num, obj_bytes in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(obj_bytes)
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
    arrendador_telefono: str | None = None,
    inquilino_telefono: str | None = None,
    metros: float | None = None,
    municipio: str | None = None,
    entidad: str | None = None,
    extras: ContractLegalExtras | None = None,
) -> bytes:
    """Genera el Contrato de Arrendamiento de Habitación justificado y con negritas legales."""
    ext = extras or ContractLegalExtras(dia_pago=min(28, max(1, fecha_inicio.day)))
    arr_ine = ext.arrendador_ine or CitizenIneData()
    inq_ine = ext.inquilino_ine or CitizenIneData()

    arr_upper = " ".join(arrendador_nombre.upper().split())
    inq_upper = " ".join(inquilino_nombre.upper().split())
    c_arr = f"C. {arr_upper}"
    c_inq = f"C. {inq_upper}"

    lugar_muni = (municipio or "la demarcación correspondiente").strip()
    lugar_entidad = (entidad or "Ciudad de México").strip()
    celebracion = fecha_inicio

    arr_curp_txt = f", CURP {arr_ine.curp}" if arr_ine.curp else ""
    inq_curp_txt = f", CURP {inq_ine.curp}" if inq_ine.curp else ""
    arr_dom = arr_ine.domicilio.strip() if arr_ine.domicilio else direccion
    inq_dom = inq_ine.domicilio.strip() if inq_ine.domicilio else "su domicilio particular"

    schedule_dates = build_payment_schedule(fecha_inicio, fecha_fin, ext.dia_pago)
    meses = len(schedule_dates)
    renta_dec = Decimal(str(pago_mes)).quantize(Decimal("0.01"))
    dep_dec = Decimal(str(deposito)).quantize(Decimal("0.01"))
    total_periodo = (renta_dec * Decimal(meses)).quantize(Decimal("0.01"))

    renta_letra = amount_to_mxn_words(renta_dec)
    dep_letra = amount_to_mxn_words(dep_dec)
    total_letra = amount_to_mxn_words(total_periodo)

    margin_x = 64.0
    body_w = 612.0 - (margin_x * 2.0)  # 484 pt
    center_x = 306.0

    # Frases que SIEMPRE deben ir en negrita cada vez que aparezcan en el contrato
    bold_terms = [
        c_arr,
        c_inq,
        arr_upper,
        inq_upper,
        "EL ARRENDADOR",
        "EL ARRENDATARIO",
        "CONTRATO DE ARRENDAMIENTO DE HABITACIÓN",
        "PRIMERA. –",
        "SEGUNDA. –",
        "TERCERA. –",
        "CUARTA. –",
        "QUINTA. –",
        "SEXTA. –",
        "SÉPTIMA. –",
        "SEPTIMA. –",
        "OCTAVA. –",
        "PRIMERA.",
        "SEGUNDA.",
        "TERCERA.",
        "CUARTA.",
        "QUINTA.",
        "SEXTA.",
        "SÉPTIMA.",
        "SEPTIMA.",
        "OCTAVA.",
    ]
    if ext.testigo_1.strip():
        bold_terms.append(f"C. {ext.testigo_1.strip().upper()}")
    if ext.testigo_2.strip():
        bold_terms.append(f"C. {ext.testigo_2.strip().upper()}")

    ops: list[_RenderOp] = []

    def spacer(h: float = 10.0, keep: bool = False) -> None:
        ops.append(_RenderOp(kind="spacer", height=h, keep_with_next=keep))

    def justified_para(txt: str, extra_bold: list[str] | None = None) -> None:
        phrases = bold_terms + (extra_bold or [])
        ops.extend(
            _layout_paragraph_ops(
                txt,
                phrases,
                margin_left=margin_x,
                max_width=body_w,
                font_size=10.5,
                line_height=15.8,
                justify=True,
            )
        )

    # Título principal (sin subtítulo de folio ni estado)
    ops.append(
        _centered_line_op(
            "CONTRATO DE ARRENDAMIENTO DE HABITACIÓN",
            center_x=center_x,
            font_size=12.5,
            bold=True,
            line_height=20.0,
            keep_with_next=True,
        )
    )
    spacer(10.0, keep=True)

    # Proemio
    justified_para(
        f"En {lugar_muni}, {lugar_entidad}, a los {celebracion.day} días del mes de "
        f"{MESES_ES[celebracion.month]} de {celebracion.year}, se reunieron por una parte el/la "
        f"{c_arr}, de acuerdo con su documento oficial de identificación credencial para votar INE, "
        f"con clave de elector {arr_ine.clave_elector}{arr_curp_txt}, con domicilio en {arr_dom}, "
        f"con carácter de EL ARRENDADOR; y de la otra parte, el/la {c_inq}, quien se identifica "
        f"con credencial para votar INE, clave de elector {inq_ine.clave_elector}{inq_curp_txt}, "
        f"con domicilio en {inq_dom}, con carácter de EL ARRENDATARIO. Ambos mayores de edad y con "
        f"plena capacidad legal para celebrar el presente CONTRATO DE ARRENDAMIENTO DE HABITACIÓN "
        f'respecto del espacio denominado "{habitacion_titulo}", ubicado en {direccion}, quienes '
        f"se sujetan al tenor de las siguientes declaraciones y cláusulas:"
    )
    spacer(12.0)

    # Declaraciones
    ops.append(
        _centered_line_op(
            "D E C L A R A C I O N E S",
            center_x=center_x,
            font_size=11.0,
            bold=True,
            line_height=18.0,
            keep_with_next=True,
        )
    )
    spacer(6.0, keep=True)

    justified_para(
        f"I.- Declara el/la {c_arr}, de acuerdo con su documento oficial de identificación "
        f"(credencial del INE, clave de elector {arr_ine.clave_elector}), ser legítimo poseedor y "
        f"contar con las facultades legales para otorgar en arrendamiento la habitación ubicada en "
        f"{direccion}"
        + (f", teniendo una superficie aproximada de {metros:.2f} m²" if metros else "")
        + ", encontrándose en condiciones adecuadas de higiene, seguridad y habitabilidad.",
        extra_bold=["I.-"],
    )
    spacer(8.0)

    justified_para(
        f"II.- Declara el/la {c_inq}, quien se acredita con credencial para votar expedida por el "
        f"Instituto Nacional Electoral (INE, clave de elector {inq_ine.clave_elector}), que conoce "
        f"físicamente y a través de la plataforma ConVive las características, servicios y reglas "
        f"de convivencia de la habitación objeto de este acuerdo, contando con capacidad económica "
        f"para cubrir puntualmente las mensualidades pactadas y destinándola exclusivamente a uso "
        f"habitacional.",
        extra_bold=["II.-"],
    )
    spacer(8.0)

    justified_para(
        f"III.- Declaran {c_arr} y {c_inq} que se reconocen mutuamente la personalidad e identidad "
        f"con la que comparecen para celebrar el presente CONTRATO DE ARRENDAMIENTO DE HABITACIÓN.",
        extra_bold=["III.-"],
    )
    spacer(12.0)

    # Cláusulas
    ops.append(
        _centered_line_op(
            "C L Á U S U L A S",
            center_x=center_x,
            font_size=11.0,
            bold=True,
            line_height=18.0,
            keep_with_next=True,
        )
    )
    spacer(6.0, keep=True)

    servicios_txt = (
        ", ".join(servicios)
        if servicios
        else "ningún servicio adicional incluido en la cuota base"
    )
    justified_para(
        f"PRIMERA. – Manifiesta {c_arr}, en su carácter de EL ARRENDADOR, que es su voluntad dar "
        f"en arrendamiento temporal la habitación denominada \"{habitacion_titulo}\", ubicada en "
        f"{direccion}, a favor de {c_inq}, en su carácter de EL ARRENDATARIO"
        + (f", contando con una superficie de {metros:.2f} m²" if metros else "")
        + f", e incluyendo dentro de la renta mensual los siguientes servicios: {servicios_txt}."
    )
    spacer(9.0)

    justified_para(
        f"SEGUNDA. – Manifiestan ambas partes que el monto del presente CONTRATO DE ARRENDAMIENTO "
        f"DE HABITACIÓN es por una renta mensual de ${float(renta_dec):,.2f} ({renta_letra}), "
        f"pagadera a más tardar el día {ext.dia_pago:02d} de cada mes. A la firma del presente "
        f"acuerdo, EL ARRENDATARIO cubrió un depósito en garantía por la cantidad de "
        f"${float(dep_dec):,.2f} ({dep_letra}), y el monto total por las {meses} "
        f"{'mensualidad pactada' if meses == 1 else 'mensualidades pactadas'} asciende a "
        f"${float(total_periodo):,.2f} ({total_letra}), mismo que se cubrirá en {meses} "
        f"{'mensualidad distribuida' if meses == 1 else 'mensualidades, distribuidas'} de la "
        f"siguiente manera:"
    )
    spacer(6.0)

    for pay_date in schedule_dates:
        date_bold = f"• {_spanish_date(pay_date)}:"
        ops.extend(
            _layout_paragraph_ops(
                f"{date_bold} ${float(renta_dec):,.2f} ({renta_letra})",
                [date_bold],
                margin_left=margin_x + 18.0,
                max_width=body_w - 18.0,
                font_size=10.2,
                line_height=15.5,
                justify=False,
            )
        )
    spacer(9.0)

    justified_para(
        f"TERCERA. – Manifiestan ambas partes que la vigencia del presente CONTRATO DE ARRENDAMIENTO "
        f"DE HABITACIÓN será obligatoria por {meses} {'mes' if meses == 1 else 'meses'}, iniciando "
        f"el día {_spanish_date(fecha_inicio)} y concluyendo el día {_spanish_date(fecha_fin)}. Al "
        f"término del plazo, EL ARRENDATARIO restituirá la posesión pacífica de la habitación a "
        f"EL ARRENDADOR en buen estado de conservación, reembolsándose el depósito en garantía "
        f"previa verificación de que no existan adeudos ni desperfectos imputables a EL ARRENDATARIO."
    )
    spacer(9.0)

    justified_para(
        "CUARTA. – Manifiesta EL ARRENDADOR que a la fecha de inicio establecida en el presente "
        "CONTRATO DE ARRENDAMIENTO DE HABITACIÓN hace entrega física del espacio a EL ARRENDATARIO "
        "en condiciones óptimas de uso, higiene y funcionamiento, obligándose EL ARRENDATARIO a "
        "destinarlo exclusivamente para habitación personal y sin facultad para subarrendarlo."
    )
    spacer(9.0)

    reglas_clean = (
        " ".join(r.strip() for r in reglas.splitlines() if r.strip())
        if reglas and reglas.strip()
        else "Respetar los horarios de descanso, mantener limpias las áreas comunes y conservar en buen estado el mobiliario e instalaciones."
    )
    justified_para(
        f"QUINTA. – Manifiestan EL ARRENDADOR y EL ARRENDATARIO que durante toda la vigencia del "
        f"acuerdo se obligan a respetar las reglas de convivencia establecidas para el inmueble: "
        f"{reglas_clean}"
    )
    spacer(9.0)

    justified_para(
        "SEXTA. – Manifiestan ambas partes que en la celebración del presente CONTRATO DE "
        "ARRENDAMIENTO DE HABITACIÓN no existió dolo, error, violencia, mala fe ni otro vicio del "
        "consentimiento que pudiera invalidarlo, obligándose a su cumplimiento cabal y de buena fe."
    )
    spacer(9.0)

    justified_para(
        f"SEPTIMA. – Para todos los efectos legales del presente CONTRATO DE ARRENDAMIENTO DE "
        f"HABITACIÓN, las partes acreditan plenamente su identidad mediante credencial para votar "
        f"expedida por el Instituto Nacional Electoral (INE): por parte de EL ARRENDADOR, "
        f"{c_arr} con Clave de Elector {arr_ine.clave_elector}, y por parte de EL ARRENDATARIO, "
        f"{c_inq} con Clave de Elector {inq_ine.clave_elector}, no existiendo duda alguna respecto "
        f"a la identidad de ambos contratantes."
    )

    has_witnesses = bool(ext.testigo_1.strip() or ext.testigo_2.strip())
    if has_witnesses:
        spacer(9.0)
        t_names = " y ".join(
            f"el/la C. {t.strip().upper()}" for t in (ext.testigo_1, ext.testigo_2) if t.strip()
        )
        justified_para(
            f"OCTAVA. – Fueron testigos de la celebración del presente CONTRATO DE ARRENDAMIENTO "
            f"DE HABITACIÓN {t_names}, mayores de edad y en pleno uso de sus facultades legales."
        )

    # -----------------------------------------------------------------------
    # Bloque de firmas centrado en dos columnas simétricas (indivisible)
    # -----------------------------------------------------------------------
    left_cx = 182.0
    right_cx = 430.0
    col_w = 212.0

    spacer(26.0, keep=True)
    ops.extend(
        _dual_centered_text_ops(
            "EL ARRENDADOR",
            "EL ARRENDATARIO",
            left_center_x=left_cx,
            right_center_x=right_cx,
            col_max_width=col_w,
            font_size=10.5,
            bold=True,
            line_height=15.0,
            keep_with_next=True,
        )
    )
    spacer(38.0, keep=True)

    # Líneas horizontales centradas en cada columna
    ops.append(_RenderOp(kind="rule", height=0.0, keep_with_next=True, rule_x=(82.0, 282.0)))
    ops.append(_RenderOp(kind="rule", height=14.0, keep_with_next=True, rule_x=(330.0, 530.0)))

    ops.extend(
        _dual_centered_text_ops(
            c_arr,
            c_inq,
            left_center_x=left_cx,
            right_center_x=right_cx,
            col_max_width=col_w,
            font_size=9.5,
            bold=True,
            line_height=13.5,
            keep_with_next=has_witnesses,
        )
    )

    if has_witnesses:
        spacer(24.0, keep=True)
        ops.append(
            _centered_line_op(
                "TESTIGOS",
                center_x=center_x,
                font_size=10.5,
                bold=True,
                line_height=15.0,
                keep_with_next=True,
            )
        )
        spacer(34.0, keep=True)
        if ext.testigo_1.strip():
            ops.append(_RenderOp(kind="rule", height=0.0, keep_with_next=True, rule_x=(82.0, 282.0)))
        if ext.testigo_2.strip():
            ops.append(_RenderOp(kind="rule", height=0.0, keep_with_next=True, rule_x=(330.0, 530.0)))
        spacer(14.0, keep=True)
        ops.extend(
            _dual_centered_text_ops(
                f"C. {ext.testigo_1.strip().upper()}" if ext.testigo_1.strip() else "",
                f"C. {ext.testigo_2.strip().upper()}" if ext.testigo_2.strip() else "",
                left_center_x=left_cx,
                right_center_x=right_cx,
                col_max_width=col_w,
                font_size=9.5,
                bold=True,
                line_height=13.5,
                keep_with_next=False,
            )
        )

    return _render_ops_to_pdf(ops)
