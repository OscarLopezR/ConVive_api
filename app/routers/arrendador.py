from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..catalogs import age_range_bounds, age_range_code
from ..config import settings
from ..database import get_db
from ..email_service import (
    contract_created_subject,
    deliver_contract_created_email,
    deliver_request_decision_email,
    request_decision_subject,
)
from ..matching import (
    CLEANLINESS_LABEL,
    OCCUPATION_LABEL,
    SCHEDULE_SHORT,
    VISITS_LABEL,
    compute_match,
    norm,
)
from ..models import (
    Contrato,
    DocumentoPdf,
    Evaluacion,
    Fotografia,
    Habitacion,
    Perfil,
    Preferencias,
    RegistroCorreo,
    Solicitud,
    Usuario,
)
from ..pdf_generator import (
    CitizenIneData,
    ContractLegalExtras,
    build_contract_pdf,
    contract_months_count,
    load_contract_extras,
    load_user_ine,
    resolve_private_pdf,
    save_contract_extras,
    save_private_ine_record,
    save_private_pdf,
    save_user_ine,
)
from ..schemas import (
    ContractCreateIn,
    ContractStatusIn,
    ContractTermsUpdateIn,
    EvaluationCreateIn,
    IneDataIn,
    LandlordProfileUpdateIn,
    RoomCreateIn,
    RoomUpdateIn,
    age_on,
)
from ..storage import MAX_IMAGE_BYTES, delete_image, detect_extension, save_image
from .auth import require_role

router = APIRouter(prefix="/arrendador", tags=["arrendador"])


class StatsOut(BaseModel):
    habitaciones: int
    solicitudes_pendientes: int
    contratos_activos: int


class CandidateOut(BaseModel):
    nombre: str
    foto: str | None = None
    edad: int | None
    ocupacion: str | None
    horario: str | None
    limpieza: str | None
    visitas: str | None
    mascotas: bool | None


class NextTenantOut(BaseModel):
    solicitud_id: int
    compatibilidad: float | None
    inquilino: CandidateOut
    habitacion_id: int
    habitacion: str
    colonia: str | None
    mensaje: str | None
    fecha_postulacion: date


class SpaceOut(BaseModel):
    id: int
    titulo: str
    precio: float
    estado: Literal["CONTRATO_ACTIVO", "DISPONIBLE", "NO_DISPONIBLE"]
    solicitudes_pendientes: int


class DashboardOut(BaseModel):
    nombre: str
    stats: StatsOut
    proximo: NextTenantOut | None
    espacios: list[SpaceOut]


class DecisionOut(BaseModel):
    id: int
    estado: str


def _candidate(tenant: Usuario) -> CandidateOut:
    p = tenant.perfil
    return CandidateOut(
        nombre=f"{tenant.nombre} {tenant.paterno}",
        foto=tenant.foto,
        edad=age_on(tenant.fecha_nacimiento) if tenant.fecha_nacimiento else None,
        ocupacion=(OCCUPATION_LABEL.get(norm(p.ocupacion), p.ocupacion) if p and p.ocupacion else None),
        horario=SCHEDULE_SHORT.get(norm(p.horario_actividad)) if p else None,
        limpieza=CLEANLINESS_LABEL.get(norm(p.habito_limpieza)) if p else None,
        visitas=VISITS_LABEL.get(norm(p.frecuencia_visitas)) if p else None,
        mascotas=p.mascotas if p else None,
    )


@router.get("/panel", response_model=DashboardOut)
def dashboard(
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    rooms = db.scalars(
        select(Habitacion).where(Habitacion.ID_arrendador == landlord.id).order_by(Habitacion.id)
    ).unique().all()
    room_ids = [r.id for r in rooms]

    pending: list[Solicitud] = []
    active_rooms: set[int] = set()
    if room_ids:
        pending = list(
            db.scalars(
                select(Solicitud).where(
                    Solicitud.ID_habitacion.in_(room_ids), Solicitud.estado_tramite == "PENDIENTE"
                )
            ).all()
        )
        active_rooms = set(
            db.scalars(
                select(Solicitud.ID_habitacion)
                .join(Contrato, Contrato.ID_solicitud == Solicitud.id)
                .where(Solicitud.ID_habitacion.in_(room_ids), Contrato.estado == "ACTIVO")
            ).all()
        )

    pending_by_room: dict[int, int] = {}
    for s in pending:
        pending_by_room[s.ID_habitacion] = pending_by_room.get(s.ID_habitacion, 0) + 1

    # Próximo inquilino: la solicitud pendiente con mayor compatibilidad (a igualdad, la más antigua).
    proximo = None
    if pending:
        best = min(
            pending,
            key=lambda s: (-(float(s.porcentaje) if s.porcentaje is not None else -1), s.fecha_postulacion, s.id),
        )
        tenant = db.get(Usuario, best.ID_inquilino)
        room = next(r for r in rooms if r.id == best.ID_habitacion)
        percent = float(best.porcentaje) if best.porcentaje is not None else None
        if percent is None:
            match = compute_match(tenant, landlord)
            percent = match.percent if match else None
        proximo = NextTenantOut(
            solicitud_id=best.id,
            compatibilidad=percent,
            inquilino=_candidate(tenant),
            habitacion_id=room.id,
            habitacion=room.titulo,
            colonia=room.colonia,
            mensaje=best.mensaje,
            fecha_postulacion=best.fecha_postulacion,
        )

    spaces = [
        SpaceOut(
            id=r.id,
            titulo=r.titulo,
            precio=float(r.precio),
            estado="CONTRATO_ACTIVO"
            if r.id in active_rooms
            else "DISPONIBLE"
            if r.disponibilidad
            else "NO_DISPONIBLE",
            solicitudes_pendientes=pending_by_room.get(r.id, 0),
        )
        for r in rooms
    ]

    return DashboardOut(
        nombre=landlord.nombre,
        stats=StatsOut(
            habitaciones=len(rooms),
            solicitudes_pendientes=len(pending),
            contratos_activos=len(active_rooms),
        ),
        proximo=proximo,
        espacios=spaces,
    )


def _resolve(
    db: Session,
    background: BackgroundTasks,
    landlord: Usuario,
    request_id: int,
    new_state: Literal["ACEPTADA", "RECHAZADA"],
) -> DecisionOut:
    solicitud = db.get(Solicitud, request_id)
    room = db.get(Habitacion, solicitud.ID_habitacion) if solicitud else None
    # Una solicitud de otra habitación responde igual que una inexistente.
    if solicitud is None or room is None or room.ID_arrendador != landlord.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solicitud no encontrada.")
    if solicitud.estado_tramite != "PENDIENTE":
        raise HTTPException(status.HTTP_409_CONFLICT, "Esta solicitud ya fue respondida.")

    tenant = db.get(Usuario, solicitud.ID_inquilino)
    solicitud.estado_tramite = new_state
    solicitud.fecha_fin = date.today()

    accepted = new_state == "ACEPTADA"
    registro: RegistroCorreo | None = None
    if tenant is not None and tenant.email:
        subject = request_decision_subject(accepted, room.titulo)
        registro = RegistroCorreo(
            asunto=subject,
            destinatario=tenant.email[:100],
            estado_envio="PENDIENTE",
            fecha_envio=datetime.utcnow(),
            ID_usuario=tenant.id,
        )
        db.add(registro)

    db.commit()

    if registro is not None and tenant is not None:
        base_url = settings.FRONTEND_URL.rstrip("/")
        action_url = (
            f"{base_url}/inquilino/solicitudes" if accepted else f"{base_url}/inquilino/explorar"
        )
        landlord_full = " ".join(
            x for x in (landlord.nombre, landlord.paterno, landlord.materno) if x
        )
        room_location = ", ".join(p for p in (room.colonia, room.delegacion, room.estado) if p)
        background.add_task(
            deliver_request_decision_email,
            registro_id=registro.id,
            to=tenant.email,
            subject=registro.asunto,
            accepted=accepted,
            tenant_name=tenant.nombre,
            landlord_name=landlord_full,
            landlord_email=landlord.email,
            landlord_phone=landlord.telefono,
            room_title=room.titulo,
            room_location=room_location,
            room_price=float(room.precio),
            action_url=action_url,
        )

    return DecisionOut(id=solicitud.id, estado=solicitud.estado_tramite)


@router.post("/solicitudes/{request_id}/aceptar", response_model=DecisionOut)
def accept_request(
    request_id: int,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    return _resolve(db, background, landlord, request_id, "ACEPTADA")


@router.post("/solicitudes/{request_id}/rechazar", response_model=DecisionOut)
def reject_request(
    request_id: int,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    return _resolve(db, background, landlord, request_id, "RECHAZADA")


# ---------------------------------------------------------------------------
# Publicar habitación
# ---------------------------------------------------------------------------

MAX_PHOTOS_PER_ROOM = 8


class RoomCreatedOut(BaseModel):
    id: int
    titulo: str


class PhotosOut(BaseModel):
    subidas: int
    total: int


@router.post("/habitaciones", response_model=RoomCreatedOut, status_code=status.HTTP_201_CREATED)
def create_room(
    data: RoomCreateIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    room = Habitacion(**data.model_dump(), disponibilidad=True, ID_arrendador=landlord.id)
    db.add(room)
    db.commit()
    return RoomCreatedOut(id=room.id, titulo=room.titulo)


@router.post(
    "/habitaciones/{room_id}/fotos",
    response_model=PhotosOut,
    status_code=status.HTTP_201_CREATED,
)
def upload_room_photos(
    room_id: int,
    files: list[UploadFile] = File(...),
    principal: int = Form(0, description="Índice (desde 0) de la foto principal entre las enviadas"),
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    room = db.get(Habitacion, room_id)
    # Una habitación ajena responde igual que una inexistente.
    if room is None or room.ID_arrendador != landlord.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Habitación no encontrada.")

    existing = db.scalar(
        select(func.count(Fotografia.id)).where(Fotografia.ID_habitacion == room.id)
    )
    if not files:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selecciona al menos una foto.")
    if existing + len(files) > MAX_PHOTOS_PER_ROOM:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Una habitación admite hasta {MAX_PHOTOS_PER_ROOM} fotos.",
        )

    # Se valida todo antes de guardar nada.
    validated: list[tuple[bytes, str]] = []
    for f in files:
        data = f.file.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"«{f.filename}» pesa más de {MAX_IMAGE_BYTES // (1024 * 1024)} MB.",
            )
        extension = detect_extension(data)
        if extension is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"«{f.filename}» no es una imagen válida (usa JPG, PNG o WebP).",
            )
        validated.append((data, extension))

    main_index = principal if 0 <= principal < len(validated) else 0
    saved_urls: list[str] = []
    try:
        for i, (data, extension) in enumerate(validated):
            url = save_image(data, extension, f"habitaciones/{room.id}")
            saved_urls.append(url)
            db.add(
                Fotografia(
                    url_fotografias=url,
                    # Solo se fija la principal si la habitación aún no tenía fotos.
                    principal=(existing == 0 and i == main_index),
                    ID_habitacion=room.id,
                )
            )
        db.commit()
    except Exception:
        db.rollback()
        for url in saved_urls:
            delete_image(url)
        raise

    return PhotosOut(subidas=len(saved_urls), total=existing + len(saved_urls))


# ---------------------------------------------------------------------------
# Mis habitaciones: listado, edición, disponibilidad y fotos
# ---------------------------------------------------------------------------


class RoomSummaryOut(BaseModel):
    id: int
    titulo: str
    colonia: str | None
    delegacion: str | None
    estado: str | None
    precio: float
    servicios: list[str]
    disponible: bool
    contrato_activo: bool
    solicitudes_pendientes: int
    foto_principal: str | None


class PhotoOut(BaseModel):
    id: int
    url: str
    principal: bool


class RoomEditOut(BaseModel):
    id: int
    titulo: str
    descripcion: str | None
    precio: float
    metros: float | None
    reglas: str | None
    serv_agua: bool
    serv_luz: bool
    serv_internet: bool
    serv_gas: bool
    calle: str | None
    exterior: str | None
    interior: str | None
    colonia: str | None
    delegacion: str | None
    estado: str | None
    c_p: str | None
    disponibilidad: bool
    fotos: list[PhotoOut]


class AvailabilityIn(BaseModel):
    disponible: bool


def _service_labels(room: Habitacion) -> list[str]:
    pairs = [
        (room.serv_agua, "Agua"),
        (room.serv_luz, "Luz"),
        (room.serv_internet, "Internet"),
        (room.serv_gas, "Gas"),
    ]
    return [label for on, label in pairs if on]


def _own_room(db: Session, landlord: Usuario, room_id: int) -> Habitacion:
    room = db.get(Habitacion, room_id)
    # Una habitación ajena responde igual que una inexistente.
    if room is None or room.ID_arrendador != landlord.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Habitación no encontrada.")
    return room


def _room_photos(db: Session, room_id: int) -> list[Fotografia]:
    return list(
        db.scalars(
            select(Fotografia)
            .where(Fotografia.ID_habitacion == room_id)
            .order_by(Fotografia.principal.desc(), Fotografia.id)
        ).all()
    )


def _edit_out(db: Session, room: Habitacion) -> RoomEditOut:
    return RoomEditOut(
        id=room.id,
        titulo=room.titulo,
        descripcion=room.descripcion,
        precio=float(room.precio),
        metros=float(room.metros) if room.metros is not None else None,
        reglas=room.reglas,
        serv_agua=room.serv_agua,
        serv_luz=room.serv_luz,
        serv_internet=room.serv_internet,
        serv_gas=room.serv_gas,
        calle=room.calle,
        exterior=room.exterior,
        interior=room.interior,
        colonia=room.colonia,
        delegacion=room.delegacion,
        estado=room.estado,
        c_p=room.c_p,
        disponibilidad=room.disponibilidad,
        fotos=[
            PhotoOut(id=p.id, url=p.url_fotografias, principal=p.principal)
            for p in _room_photos(db, room.id)
        ],
    )


@router.get("/habitaciones", response_model=list[RoomSummaryOut])
def my_rooms(
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    rooms = db.scalars(
        select(Habitacion).where(Habitacion.ID_arrendador == landlord.id).order_by(Habitacion.id)
    ).unique().all()
    ids = [r.id for r in rooms]
    if not ids:
        return []

    pending = dict(
        db.execute(
            select(Solicitud.ID_habitacion, func.count(Solicitud.id))
            .where(Solicitud.ID_habitacion.in_(ids), Solicitud.estado_tramite == "PENDIENTE")
            .group_by(Solicitud.ID_habitacion)
        ).all()
    )
    active = set(
        db.scalars(
            select(Solicitud.ID_habitacion)
            .join(Contrato, Contrato.ID_solicitud == Solicitud.id)
            .where(Solicitud.ID_habitacion.in_(ids), Contrato.estado == "ACTIVO")
        ).all()
    )
    main_photo: dict[int, str] = {}
    for photo in db.scalars(
        select(Fotografia)
        .where(Fotografia.ID_habitacion.in_(ids))
        .order_by(Fotografia.principal.desc(), Fotografia.id)
    ).all():
        main_photo.setdefault(photo.ID_habitacion, photo.url_fotografias)

    return [
        RoomSummaryOut(
            id=r.id,
            titulo=r.titulo,
            colonia=r.colonia,
            delegacion=r.delegacion,
            estado=r.estado,
            precio=float(r.precio),
            servicios=_service_labels(r),
            disponible=r.disponibilidad,
            contrato_activo=r.id in active,
            solicitudes_pendientes=pending.get(r.id, 0),
            foto_principal=main_photo.get(r.id),
        )
        for r in rooms
    ]


@router.get("/habitaciones/{room_id}", response_model=RoomEditOut)
def get_room(
    room_id: int,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    return _edit_out(db, _own_room(db, landlord, room_id))


@router.put("/habitaciones/{room_id}", response_model=RoomEditOut)
def update_room(
    room_id: int,
    data: RoomUpdateIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    room = _own_room(db, landlord, room_id)
    for field, value in data.model_dump().items():
        setattr(room, field, value)
    db.commit()
    return _edit_out(db, room)


@router.patch("/habitaciones/{room_id}/disponibilidad", response_model=RoomSummaryOut)
def set_availability(
    room_id: int,
    data: AvailabilityIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    room = _own_room(db, landlord, room_id)
    room.disponibilidad = data.disponible
    db.commit()
    # Se reutiliza el listado para devolver la tarjeta ya actualizada.
    return next(r for r in my_rooms(db, landlord) if r.id == room.id)


@router.put("/habitaciones/{room_id}/fotos/{photo_id}/principal", response_model=list[PhotoOut])
def set_main_photo(
    room_id: int,
    photo_id: int,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    room = _own_room(db, landlord, room_id)
    photos = _room_photos(db, room.id)
    if photo_id not in {p.id for p in photos}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Foto no encontrada.")
    for p in photos:
        p.principal = p.id == photo_id
    db.commit()
    return [PhotoOut(id=p.id, url=p.url_fotografias, principal=p.principal) for p in _room_photos(db, room.id)]


@router.delete("/habitaciones/{room_id}/fotos/{photo_id}", response_model=list[PhotoOut])
def delete_photo(
    room_id: int,
    photo_id: int,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    room = _own_room(db, landlord, room_id)
    photos = _room_photos(db, room.id)
    target = next((p for p in photos if p.id == photo_id), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Foto no encontrada.")
    if len(photos) == 1:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "La habitación debe conservar al menos una foto."
        )

    url, was_main = target.url_fotografias, target.principal
    db.delete(target)
    remaining = [p for p in photos if p.id != photo_id]
    if was_main:  # la siguiente foto pasa a ser la principal
        remaining[0].principal = True
    db.commit()
    delete_image(url)
    return [PhotoOut(id=p.id, url=p.url_fotografias, principal=p.principal) for p in _room_photos(db, room.id)]


# ---------------------------------------------------------------------------
# Solicitudes recibidas y revisión de candidatos
# ---------------------------------------------------------------------------

LANDLORD_REQUEST_STATES = ("PENDIENTE", "ACEPTADA", "RECHAZADA", "CANCELADA")

CLEANLINESS_SHORT = {"high": "Alta", "medium": "Media", "low": "Relajada"}
VISITS_DETAIL = {
    "low": "Visitas poco frecuentes",
    "medium": "Visitas ocasionales",
    "high": "Visitas frecuentes",
}


class LandlordRequestRoomOut(BaseModel):
    id: int
    titulo: str
    precio: float
    colonia: str | None
    delegacion: str | None
    estado: str | None


class CandidateDetailOut(BaseModel):
    id: int
    nombre_completo: str
    nombre_corto: str
    foto: str | None = None
    edad: int | None
    ocupacion: str | None
    limpieza: str | None
    horario: str | None
    mascotas_visitas: str
    tiene_mascotas: bool | None
    calificacion: float | None = None
    evaluaciones: int = 0


class TenantReviewOut(BaseModel):
    id: int
    autor: str
    calificacion: int
    comentarios: str | None
    fecha: date


class LandlordRequestItemOut(BaseModel):
    id: int
    estado: str
    compatibilidad: float | None
    mensaje: str | None
    fecha_postulacion: date
    fecha_fin: date | None
    candidato: CandidateDetailOut
    habitacion: LandlordRequestRoomOut
    contrato_id: int | None


class LandlordRequestsOut(BaseModel):
    items: list[LandlordRequestItemOut]
    conteos: dict[str, int]


class CandidateReviewOut(LandlordRequestItemOut):
    coincidencias: list[str]
    resumen_compatibilidad: str
    resenas: list[TenantReviewOut] = []


def _candidate_detail(
    tenant: Usuario,
    rating_avg: float | None = None,
    rating_count: int = 0,
) -> CandidateDetailOut:
    p = tenant.perfil
    full_name = " ".join(x for x in (tenant.nombre, tenant.paterno, tenant.materno) if x)
    occ = OCCUPATION_LABEL.get(norm(p.ocupacion), p.ocupacion) if p and p.ocupacion else None
    clean = CLEANLINESS_SHORT.get(norm(p.habito_limpieza), p.habito_limpieza) if p and p.habito_limpieza else None
    sched = SCHEDULE_SHORT.get(norm(p.horario_actividad), p.horario_actividad) if p and p.horario_actividad else None

    pets_txt = "Con mascotas" if (p and p.mascotas) else "Sin mascotas"
    visits_txt = VISITS_DETAIL.get(norm(p.frecuencia_visitas) if p else None, "Visitas ocasionales")
    return CandidateDetailOut(
        id=tenant.id,
        nombre_completo=full_name,
        nombre_corto=f"{tenant.nombre} {tenant.paterno}",
        foto=tenant.foto,
        edad=age_on(tenant.fecha_nacimiento) if tenant.fecha_nacimiento else None,
        ocupacion=occ,
        limpieza=clean,
        horario=sched,
        mascotas_visitas=f"{pets_txt} · {visits_txt}",
        tiene_mascotas=p.mascotas if p else None,
        calificacion=round(float(rating_avg), 1) if rating_avg is not None else None,
        evaluaciones=rating_count,
    )


def _request_percent(solicitud: Solicitud, tenant: Usuario, landlord: Usuario) -> float | None:
    if solicitud.porcentaje is not None:
        return float(solicitud.porcentaje)
    match = compute_match(tenant, landlord)
    return match.percent if match else None


@router.get("/solicitudes", response_model=LandlordRequestsOut)
def landlord_requests(
    estado: Literal["PENDIENTE", "ACEPTADA", "RECHAZADA", "CANCELADA"] | None = None,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    rows = (
        db.execute(
            select(Solicitud, Habitacion, Usuario)
            .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
            .join(Usuario, Usuario.id == Solicitud.ID_inquilino)
            .where(Habitacion.ID_arrendador == landlord.id)
            .order_by(Solicitud.id.desc())
        )
        .unique()
        .all()
    )

    sol_ids = [s.id for s, _, _ in rows]
    tenant_ids = list({t.id for _, _, t in rows})
    contracts_by_sol: dict[int, int] = {}
    ratings_by_tenant: dict[int, tuple[float | None, int]] = {}
    if sol_ids:
        contracts_by_sol = dict(
            db.execute(
                select(Contrato.ID_solicitud, Contrato.id).where(Contrato.ID_solicitud.in_(sol_ids))
            ).all()
        )
    if tenant_ids:
        ratings_by_tenant = {
            uid: (float(avg) if avg is not None else None, int(cnt))
            for uid, avg, cnt in db.execute(
                select(
                    Evaluacion.ID_evaluado,
                    func.avg(Evaluacion.calificacion),
                    func.count(Evaluacion.id),
                )
                .where(Evaluacion.ID_evaluado.in_(tenant_ids))
                .group_by(Evaluacion.ID_evaluado)
            ).all()
        }

    counts = {st: 0 for st in LANDLORD_REQUEST_STATES}
    items: list[LandlordRequestItemOut] = []
    for solicitud, room, tenant in rows:
        counts[solicitud.estado_tramite] = counts.get(solicitud.estado_tramite, 0) + 1
        if estado and solicitud.estado_tramite != estado:
            continue
        r_avg, r_cnt = ratings_by_tenant.get(tenant.id, (None, 0))
        items.append(
            LandlordRequestItemOut(
                id=solicitud.id,
                estado=solicitud.estado_tramite,
                compatibilidad=_request_percent(solicitud, tenant, landlord),
                mensaje=solicitud.mensaje,
                fecha_postulacion=solicitud.fecha_postulacion,
                fecha_fin=solicitud.fecha_fin,
                candidato=_candidate_detail(tenant, r_avg, r_cnt),
                habitacion=LandlordRequestRoomOut(
                    id=room.id,
                    titulo=room.titulo,
                    precio=float(room.precio),
                    colonia=room.colonia,
                    delegacion=room.delegacion,
                    estado=room.estado,
                ),
                contrato_id=contracts_by_sol.get(solicitud.id),
            )
        )

    return LandlordRequestsOut(items=items, conteos=counts)


@router.get("/solicitudes/{request_id}", response_model=CandidateReviewOut)
def get_candidate_review(
    request_id: int,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    solicitud = db.get(Solicitud, request_id)
    room = db.get(Habitacion, solicitud.ID_habitacion) if solicitud else None
    if solicitud is None or room is None or room.ID_arrendador != landlord.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solicitud no encontrada.")

    tenant = db.get(Usuario, solicitud.ID_inquilino)
    match = compute_match(tenant, landlord)
    reasons = match.reasons if match else []
    contrato_id = db.scalar(select(Contrato.id).where(Contrato.ID_solicitud == solicitud.id))

    avg, total = db.execute(
        select(func.avg(Evaluacion.calificacion), func.count(Evaluacion.id)).where(
            Evaluacion.ID_evaluado == tenant.id
        )
    ).one()
    review_rows = db.execute(
        select(Evaluacion, Usuario)
        .join(Usuario, Usuario.id == Evaluacion.ID_evaluador)
        .where(Evaluacion.ID_evaluado == tenant.id)
        .order_by(Evaluacion.fecha.desc(), Evaluacion.id.desc())
        .limit(10)
    ).all()
    resenas = [
        TenantReviewOut(
            id=ev.id,
            autor=f"{autor.nombre} {autor.paterno[0]}." if autor.paterno else autor.nombre,
            calificacion=ev.calificacion,
            comentarios=ev.comentarios,
            fecha=ev.fecha,
        )
        for ev, autor in review_rows
    ]

    if reasons:
        joined = ", ".join(r.lower() for r in reasons[:2])
        summary = f"Coincidencia en {joined}. Revisa los horarios y las reglas con {tenant.nombre}."
    else:
        summary = f"Revisa los hábitos, horarios y las reglas de convivencia con {tenant.nombre}."

    return CandidateReviewOut(
        id=solicitud.id,
        estado=solicitud.estado_tramite,
        compatibilidad=_request_percent(solicitud, tenant, landlord),
        mensaje=solicitud.mensaje,
        fecha_postulacion=solicitud.fecha_postulacion,
        fecha_fin=solicitud.fecha_fin,
        candidato=_candidate_detail(
            tenant,
            float(avg) if avg is not None else None,
            int(total),
        ),
        habitacion=LandlordRequestRoomOut(
            id=room.id,
            titulo=room.titulo,
            precio=float(room.precio),
            colonia=room.colonia,
            delegacion=room.delegacion,
            estado=room.estado,
        ),
        contrato_id=contrato_id,
        coincidencias=reasons,
        resumen_compatibilidad=summary,
        resenas=resenas,
    )


# ---------------------------------------------------------------------------
# Contratos, documentos PDF privados y evaluación de convivencia
# ---------------------------------------------------------------------------

CONTRACT_STATES = ("ACTIVO", "FINALIZADO", "CANCELADO")


class AcceptedApplicationOptionOut(BaseModel):
    solicitud_id: int
    inquilino_nombre: str
    arrendador_nombre: str
    habitacion_id: int
    habitacion_titulo: str
    precio_sugerido: float


class DocumentOut(BaseModel):
    id: int
    tipo_documento: str
    fecha_generacion: datetime


class ReceivedEvaluationOut(BaseModel):
    calificacion: int
    comentarios: str | None
    fecha: date
    evaluador_nombre: str


class ContractItemOut(BaseModel):
    id: int
    solicitud_id: int
    estado: str
    pago_mes: float
    deposito: float
    fecha_inicio: date
    fecha_fin: date
    dia_pago: int
    meses_vigencia: int
    inquilino_id: int
    inquilino_nombre: str
    arrendador_nombre: str
    habitacion_id: int
    habitacion_titulo: str
    ubicacion: str
    documentos: list[DocumentOut]
    evaluado_por_mi: bool
    mi_calificacion: int | None
    mi_comentario: str | None = None
    evaluacion_recibida: ReceivedEvaluationOut | None = None
    mi_ine_verificado: bool
    mi_clave_elector: str | None
    mi_curp: str | None
    mi_domicilio_ine: str | None
    inquilino_ine_verificado: bool


class ContractsListOut(BaseModel):
    items: list[ContractItemOut]
    conteos: dict[str, int]


def _full_address(room: Habitacion) -> str:
    street = " ".join(
        x
        for x in (
            room.calle,
            f"Ext. {room.exterior}" if room.exterior else None,
            f"Int. {room.interior}" if room.interior else None,
        )
        if x
    )
    parts = [street, room.colonia, room.delegacion, room.estado, f"C.P. {room.c_p}" if room.c_p else None]
    return ", ".join(p for p in parts if p) or room.titulo


def _ensure_contract_pdf(
    db: Session,
    contrato: Contrato,
    room: Habitacion,
    landlord: Usuario,
    tenant: Usuario,
    *,
    force_regenerate: bool = False,
) -> DocumentoPdf:
    """Devuelve el documento PDF del contrato; si no existe, falta el archivo o se pide regenerar, lo construye."""
    doc = db.scalars(
        select(DocumentoPdf)
        .where(
            DocumentoPdf.ID_contrato == contrato.id,
            DocumentoPdf.tipo_documento == "Contrato de arrendamiento",
        )
        .order_by(DocumentoPdf.id.desc())
    ).first()

    if not force_regenerate and doc is not None and resolve_private_pdf(doc.url_archivo) is not None:
        return doc

    extras = load_contract_extras(
        contrato.id,
        default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
        landlord_id=landlord.id,
        tenant_id=tenant.id,
    )
    arr_full = " ".join(x for x in (landlord.nombre, landlord.paterno, landlord.materno) if x)
    inq_full = " ".join(x for x in (tenant.nombre, tenant.paterno, tenant.materno) if x)

    pdf_bytes = build_contract_pdf(
        contrato_id=contrato.id,
        arrendador_nombre=arr_full,
        arrendador_email=landlord.email,
        arrendador_telefono=landlord.telefono,
        inquilino_nombre=inq_full,
        inquilino_email=tenant.email,
        inquilino_telefono=tenant.telefono,
        habitacion_titulo=room.titulo,
        direccion=_full_address(room),
        servicios=_service_labels(room),
        reglas=room.reglas,
        pago_mes=contrato.pago_mes,
        deposito=contrato.deposito,
        fecha_inicio=contrato.fecha_inicio,
        fecha_fin=contrato.fecha_fin,
        estado=contrato.estado,
        metros=float(room.metros) if room.metros is not None else None,
        municipio=room.delegacion,
        entidad=room.estado,
        extras=extras,
    )
    rel_path = save_private_pdf(pdf_bytes, contrato.id)

    if doc is None:
        doc = DocumentoPdf(
            tipo_documento="Contrato de arrendamiento",
            url_archivo=rel_path,
            fecha_generacion=datetime.utcnow(),
            ID_contrato=contrato.id,
        )
        db.add(doc)
    else:
        doc.url_archivo = rel_path
        doc.fecha_generacion = datetime.utcnow()
    db.commit()
    db.refresh(doc)
    return doc


def _own_contract_bundle(
    db: Session, landlord: Usuario, contract_id: int
) -> tuple[Contrato, Solicitud, Habitacion, Usuario]:
    row = db.execute(
        select(Contrato, Solicitud, Habitacion, Usuario)
        .join(Solicitud, Solicitud.id == Contrato.ID_solicitud)
        .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
        .join(Usuario, Usuario.id == Solicitud.ID_inquilino)
        .where(Contrato.id == contract_id)
    ).unique().first()
    if row is None or row[2].ID_arrendador != landlord.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contrato no encontrado.")
    return row


@router.get("/solicitudes-aceptadas", response_model=list[AcceptedApplicationOptionOut])
def accepted_applications_without_contract(
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    rows = (
        db.execute(
            select(Solicitud, Habitacion, Usuario)
            .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
            .join(Usuario, Usuario.id == Solicitud.ID_inquilino)
            .outerjoin(Contrato, Contrato.ID_solicitud == Solicitud.id)
            .where(
                Habitacion.ID_arrendador == landlord.id,
                Solicitud.estado_tramite == "ACEPTADA",
                Contrato.id.is_(None),
            )
            .order_by(Solicitud.id.desc())
        )
        .unique()
        .all()
    )
    landlord_name = " ".join(x for x in (landlord.nombre, landlord.paterno, landlord.materno) if x)
    return [
        AcceptedApplicationOptionOut(
            solicitud_id=sol.id,
            inquilino_nombre=" ".join(x for x in (tenant.nombre, tenant.paterno, tenant.materno) if x),
            arrendador_nombre=landlord_name,
            habitacion_id=room.id,
            habitacion_titulo=room.titulo,
            precio_sugerido=float(room.precio),
        )
        for sol, room, tenant in rows
    ]


@router.post("/contratos", response_model=ContractItemOut, status_code=status.HTTP_201_CREATED)
def create_contract(
    data: ContractCreateIn,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    solicitud = db.get(Solicitud, data.solicitud_id)
    room = db.get(Habitacion, solicitud.ID_habitacion) if solicitud else None
    if solicitud is None or room is None or room.ID_arrendador != landlord.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solicitud no encontrada.")
    if solicitud.estado_tramite != "ACEPTADA":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Solo puedes crear un contrato a partir de una solicitud aceptada.",
        )
    existing = db.scalar(select(Contrato.id).where(Contrato.ID_solicitud == solicitud.id))
    if existing is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Esta solicitud ya cuenta con un contrato registrado."
        )

    tenant = db.get(Usuario, solicitud.ID_inquilino)
    contrato = Contrato(
        pago_mes=data.pago_mes,
        deposito=data.deposito,
        estado=data.estado,
        fecha_inicio=data.fecha_inicio,
        fecha_fin=data.fecha_fin,
        ID_solicitud=solicitud.id,
    )
    if data.estado == "ACTIVO":
        room.disponibilidad = False
    db.add(contrato)
    db.commit()
    db.refresh(contrato)

    dia_pago = data.dia_pago or min(28, max(1, data.fecha_inicio.day))
    arr_ine = load_user_ine(landlord.id)
    inq_ine = load_user_ine(tenant.id)
    save_contract_extras(
        contrato.id,
        ContractLegalExtras(
            dia_pago=dia_pago,
            testigo_1=data.testigo_1 or "",
            testigo_2=data.testigo_2 or "",
            arrendador_ine=arr_ine,
            inquilino_ine=inq_ine,
        ),
    )

    both_verified = bool(
        arr_ine.verificado
        and arr_ine.clave_elector
        and inq_ine.verificado
        and inq_ine.clave_elector
    )
    docs_out: list[DocumentOut] = []
    if both_verified:
        doc = _ensure_contract_pdf(db, contrato, room, landlord, tenant, force_regenerate=True)
        docs_out.append(
            DocumentOut(
                id=doc.id,
                tipo_documento=doc.tipo_documento,
                fecha_generacion=doc.fecha_generacion,
            )
        )
    loc = " · ".join(p for p in (room.colonia, room.delegacion, room.estado) if p)
    meses_vigencia = contract_months_count(contrato.fecha_inicio, contrato.fecha_fin)
    landlord_full = " ".join(x for x in (landlord.nombre, landlord.paterno, landlord.materno) if x)
    tenant_full = " ".join(x for x in (tenant.nombre, tenant.paterno, tenant.materno) if x)

    if tenant is not None and tenant.email:
        registro = RegistroCorreo(
            asunto=contract_created_subject(room.titulo),
            destinatario=tenant.email[:100],
            estado_envio="PENDIENTE",
            fecha_envio=datetime.utcnow(),
            ID_usuario=tenant.id,
        )
        db.add(registro)
        db.commit()
        base_url = settings.FRONTEND_URL.rstrip("/")
        background.add_task(
            deliver_contract_created_email,
            registro_id=registro.id,
            to=tenant.email,
            subject=registro.asunto,
            tenant_name=tenant.nombre,
            landlord_name=landlord_full,
            room_title=room.titulo,
            pago_mes=float(contrato.pago_mes),
            deposito=float(contrato.deposito),
            dia_pago=dia_pago,
            fecha_inicio=contrato.fecha_inicio.isoformat(),
            fecha_fin=contrato.fecha_fin.isoformat(),
            meses_vigencia=meses_vigencia,
            action_url=f"{base_url}/inquilino/contrato",
        )

    return ContractItemOut(
        id=contrato.id,
        solicitud_id=solicitud.id,
        estado=contrato.estado,
        pago_mes=float(contrato.pago_mes),
        deposito=float(contrato.deposito),
        fecha_inicio=contrato.fecha_inicio,
        fecha_fin=contrato.fecha_fin,
        dia_pago=dia_pago,
        meses_vigencia=meses_vigencia,
        inquilino_id=tenant.id,
        inquilino_nombre=tenant_full,
        arrendador_nombre=landlord_full,
        habitacion_id=room.id,
        habitacion_titulo=room.titulo,
        ubicacion=loc,
        documentos=docs_out,
        evaluado_por_mi=False,
        mi_calificacion=None,
        mi_comentario=None,
        evaluacion_recibida=None,
        mi_ine_verificado=bool(arr_ine.verificado and arr_ine.clave_elector),
        mi_clave_elector=arr_ine.clave_elector or None,
        mi_curp=arr_ine.curp or None,
        mi_domicilio_ine=arr_ine.domicilio or None,
        inquilino_ine_verificado=bool(inq_ine.verificado and inq_ine.clave_elector),
    )


@router.get("/contratos", response_model=ContractsListOut)
def landlord_contracts(
    estado: Literal["ACTIVO", "FINALIZADO", "CANCELADO"] | None = Query(default=None),
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    rows = (
        db.execute(
            select(Contrato, Solicitud, Habitacion, Usuario)
            .join(Solicitud, Solicitud.id == Contrato.ID_solicitud)
            .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
            .join(Usuario, Usuario.id == Solicitud.ID_inquilino)
            .where(Habitacion.ID_arrendador == landlord.id)
            .order_by(Contrato.id.desc())
        )
        .unique()
        .all()
    )

    contract_ids = [c.id for c, _, _, _ in rows]
    docs_by_contract: dict[int, list[DocumentOut]] = {}
    my_eval_by_contract: dict[int, Evaluacion] = {}
    received_eval_by_contract: dict[int, Evaluacion] = {}
    if contract_ids:
        for d in db.scalars(
            select(DocumentoPdf)
            .where(DocumentoPdf.ID_contrato.in_(contract_ids))
            .order_by(DocumentoPdf.id.desc())
        ).all():
            docs_by_contract.setdefault(d.ID_contrato, []).append(
                DocumentOut(
                    id=d.id,
                    tipo_documento=d.tipo_documento,
                    fecha_generacion=d.fecha_generacion,
                )
            )
        for ev in db.scalars(
            select(Evaluacion).where(Evaluacion.ID_contrato.in_(contract_ids))
        ).all():
            if ev.ID_evaluador == landlord.id:
                my_eval_by_contract[ev.ID_contrato] = ev
            elif ev.ID_evaluado == landlord.id:
                received_eval_by_contract[ev.ID_contrato] = ev

    counts = {st: 0 for st in CONTRACT_STATES}
    items: list[ContractItemOut] = []
    landlord_name = " ".join(x for x in (landlord.nombre, landlord.paterno, landlord.materno) if x)

    for contrato, solicitud, room, tenant in rows:
        counts[contrato.estado] = counts.get(contrato.estado, 0) + 1
        if estado and contrato.estado != estado:
            continue
        docs = docs_by_contract.get(contrato.id)
        if not docs:
            docs = [
                DocumentOut(
                    id=0,
                    tipo_documento="Contrato de arrendamiento",
                    fecha_generacion=datetime.combine(contrato.fecha_inicio, datetime.min.time()),
                )
            ]
        extras = load_contract_extras(
            contrato.id,
            default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
            landlord_id=landlord.id,
            tenant_id=tenant.id,
        )
        arr_ine = extras.arrendador_ine or CitizenIneData()
        inq_ine = extras.inquilino_ine or CitizenIneData()

        loc = " · ".join(p for p in (room.colonia, room.delegacion, room.estado) if p)
        my_ev = my_eval_by_contract.get(contrato.id)
        rec_ev = received_eval_by_contract.get(contrato.id)
        tenant_full = " ".join(
            x for x in (tenant.nombre, tenant.paterno, tenant.materno) if x
        )
        items.append(
            ContractItemOut(
                id=contrato.id,
                solicitud_id=solicitud.id,
                estado=contrato.estado,
                pago_mes=float(contrato.pago_mes),
                deposito=float(contrato.deposito),
                fecha_inicio=contrato.fecha_inicio,
                fecha_fin=contrato.fecha_fin,
                dia_pago=extras.dia_pago,
                meses_vigencia=contract_months_count(contrato.fecha_inicio, contrato.fecha_fin),
                inquilino_id=tenant.id,
                inquilino_nombre=tenant_full,
                arrendador_nombre=landlord_name,
                habitacion_id=room.id,
                habitacion_titulo=room.titulo,
                ubicacion=loc,
                documentos=docs,
                evaluado_por_mi=my_ev is not None,
                mi_calificacion=my_ev.calificacion if my_ev else None,
                mi_comentario=my_ev.comentarios if my_ev else None,
                evaluacion_recibida=(
                    ReceivedEvaluationOut(
                        calificacion=rec_ev.calificacion,
                        comentarios=rec_ev.comentarios,
                        fecha=rec_ev.fecha,
                        evaluador_nombre=tenant_full,
                    )
                    if rec_ev
                    else None
                ),
                mi_ine_verificado=bool(arr_ine.verificado and arr_ine.clave_elector),
                mi_clave_elector=arr_ine.clave_elector or None,
                mi_curp=arr_ine.curp or None,
                mi_domicilio_ine=arr_ine.domicilio or None,
                inquilino_ine_verificado=bool(inq_ine.verificado and inq_ine.clave_elector),
            )
        )

    return ContractsListOut(items=items, conteos=counts)


@router.patch("/contratos/{contract_id}/condiciones", response_model=DecisionOut)
def update_contract_terms(
    contract_id: int,
    data: ContractTermsUpdateIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    contrato, _, room, tenant = _own_contract_bundle(db, landlord, contract_id)
    extras = load_contract_extras(
        contrato.id,
        default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
        landlord_id=landlord.id,
        tenant_id=tenant.id,
    )
    extras.dia_pago = data.dia_pago
    extras.testigo_1 = data.testigo_1 or ""
    extras.testigo_2 = data.testigo_2 or ""
    save_contract_extras(contrato.id, extras)
    _ensure_contract_pdf(db, contrato, room, landlord, tenant, force_regenerate=True)
    return DecisionOut(id=contrato.id, estado="ACTUALIZADO")


@router.post("/contratos/{contract_id}/ine", response_model=DecisionOut)
def register_landlord_ine(
    contract_id: int,
    data: IneDataIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    contrato, _, room, tenant = _own_contract_bundle(db, landlord, contract_id)

    ine_data = CitizenIneData(
        clave_elector=data.clave_elector,
        curp=data.curp,
        domicilio=data.domicilio,
        verificado=True,
        fecha_verificacion=datetime.utcnow().isoformat(timespec="seconds"),
    )
    save_user_ine(landlord.id, ine_data)
    rel_record = save_private_ine_record(ine_data, contrato.id, "arrendador")

    ine_doc = db.scalars(
        select(DocumentoPdf).where(
            DocumentoPdf.ID_contrato == contrato.id,
            DocumentoPdf.tipo_documento.in_(
                ("Acreditación INE Arrendador", "Identificación INE Arrendador")
            ),
        )
    ).first()
    if ine_doc is None:
        db.add(
            DocumentoPdf(
                tipo_documento="Acreditación INE Arrendador",
                url_archivo=rel_record,
                fecha_generacion=datetime.utcnow(),
                ID_contrato=contrato.id,
            )
        )
    else:
        ine_doc.tipo_documento = "Acreditación INE Arrendador"
        ine_doc.url_archivo = rel_record
        ine_doc.fecha_generacion = datetime.utcnow()

    extras = load_contract_extras(
        contrato.id,
        default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
        landlord_id=landlord.id,
        tenant_id=tenant.id,
    )
    extras.arrendador_ine = ine_data
    save_contract_extras(contrato.id, extras)
    db.commit()

    if extras.inquilino_ine and extras.inquilino_ine.verificado and extras.inquilino_ine.clave_elector:
        _ensure_contract_pdf(db, contrato, room, landlord, tenant, force_regenerate=True)
    return DecisionOut(id=contrato.id, estado="INE_VERIFICADO")


@router.patch("/contratos/{contract_id}/estado", response_model=DecisionOut)
def update_contract_status(
    contract_id: int,
    data: ContractStatusIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    contrato, _, room, tenant = _own_contract_bundle(db, landlord, contract_id)
    if contrato.estado != "ACTIVO":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Solo puedes finalizar o cancelar un contrato activo."
        )
    contrato.estado = data.estado
    room.disponibilidad = True
    db.commit()
    return DecisionOut(id=contrato.id, estado=contrato.estado)


@router.get("/contratos/{contract_id}/pdf")
def download_contract_pdf(
    contract_id: int,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    contrato, _, room, tenant = _own_contract_bundle(db, landlord, contract_id)
    extras = load_contract_extras(
        contrato.id,
        default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
        landlord_id=landlord.id,
        tenant_id=tenant.id,
    )
    faltantes: list[str] = []
    if not (extras.arrendador_ine and extras.arrendador_ine.verificado and extras.arrendador_ine.clave_elector):
        faltantes.append("Arrendador")
    if not (extras.inquilino_ine and extras.inquilino_ine.verificado and extras.inquilino_ine.clave_elector):
        faltantes.append("Inquilino")
    if faltantes:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Para descargar el contrato es obligatorio que ambas partes acrediten los datos de su INE (falta: {', '.join(faltantes)}).",
        )

    doc = _ensure_contract_pdf(db, contrato, room, landlord, tenant, force_regenerate=True)
    path = resolve_private_pdf(doc.url_archivo)
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "El archivo PDF no está disponible.")
    return FileResponse(
        path=path,
        media_type="application/pdf",
        filename=f"ConVive-Contrato-{contrato.id}.pdf",
    )


@router.post(
    "/contratos/{contract_id}/evaluar",
    response_model=DecisionOut,
    status_code=status.HTTP_201_CREATED,
)
def evaluate_tenant(
    contract_id: int,
    data: EvaluationCreateIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    contrato, _, _, tenant = _own_contract_bundle(db, landlord, contract_id)
    already = db.scalar(
        select(Evaluacion.id).where(
            Evaluacion.ID_contrato == contrato.id,
            Evaluacion.ID_evaluador == landlord.id,
        )
    )
    if already is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Ya registraste tu evaluación para este acuerdo."
        )

    ev = Evaluacion(
        calificacion=data.calificacion,
        comentarios=data.comentarios,
        fecha=date.today(),
        ID_evaluador=landlord.id,
        ID_evaluado=tenant.id,
        ID_contrato=contrato.id,
    )
    db.add(ev)
    db.commit()
    return DecisionOut(id=ev.id, estado="REGISTRADA")


# ---------------------------------------------------------------------------
# Perfil, foto y preferencias de convivencia del arrendador
# ---------------------------------------------------------------------------


class LandlordProfileOut(BaseModel):
    nombre: str
    apellidos: str
    email: str
    telefono: str | None
    foto: str | None
    fecha_nacimiento: date | None
    occupation: str
    schedule: str
    has_pets: bool
    tenant_occupation: str
    tenant_schedule: str
    tenant_cleanliness: str
    visits_allowed: str
    pets_allowed: str
    smoking: str
    age_range: str
    gender_preference: str
    perfil_completo: bool


class LandlordAvatarOut(BaseModel):
    foto: str | None


def _landlord_profile_out(user: Usuario) -> LandlordProfileOut:
    p, pref = user.perfil, user.preferencias
    occ_norm = norm(p.ocupacion) if p else None
    occupation = occ_norm if occ_norm in ("student", "professional", "other") else ("other" if (p and p.ocupacion) else "professional")

    sched_norm = norm(p.horario_actividad) if p else None
    schedule = sched_norm if sched_norm in ("day", "night", "mixed") else "day"

    t_occ = norm(pref.ocupacion_preferida) if pref else None
    tenant_occupation = t_occ if t_occ in ("any", "student", "professional") else "any"

    t_sched = norm(pref.horario_preferido) if pref else None
    tenant_schedule = t_sched if t_sched in ("any", "day", "night") else "any"

    t_clean = norm(pref.limpieza_preferida) if pref else None
    tenant_cleanliness = t_clean if t_clean in ("high", "medium", "low") else "high"

    v_allow = norm(pref.visitas_permitidas) if pref else None
    visits_allowed = v_allow if v_allow in ("none", "some", "many") else "some"

    if pref and pref.mascotas_permitidas in ("no", "small", "yes"):
        pets_allowed = pref.mascotas_permitidas
    elif pref and pref.mascotas:
        pets_allowed = "yes"
    else:
        pets_allowed = "no"

    smoking = "any" if (pref and pref.fumar) else "no"
    age_range = age_range_code(pref.edad_minima, pref.edad_maxima) if pref else "any"
    gender = pref.genero_preferido if (pref and pref.genero_preferido in ("any", "female", "male")) else "any"

    return LandlordProfileOut(
        nombre=user.nombre,
        apellidos=" ".join(x for x in (user.paterno, user.materno) if x),
        email=user.email,
        telefono=user.telefono,
        foto=user.foto,
        fecha_nacimiento=user.fecha_nacimiento,
        occupation=occupation,
        schedule=schedule,
        has_pets=bool(p and p.mascotas),
        tenant_occupation=tenant_occupation,
        tenant_schedule=tenant_schedule,
        tenant_cleanliness=tenant_cleanliness,
        visits_allowed=visits_allowed,
        pets_allowed=pets_allowed,
        smoking=smoking,
        age_range=age_range,
        gender_preference=gender,
        perfil_completo=bool(user.fecha_nacimiento and pref is not None),
    )


@router.get("/perfil", response_model=LandlordProfileOut)
def get_landlord_profile(landlord: Usuario = Depends(require_role("ARRENDADOR"))):
    return _landlord_profile_out(landlord)


@router.put("/perfil", response_model=LandlordProfileOut)
def update_landlord_profile(
    data: LandlordProfileUpdateIn,
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    partes = data.apellidos.split()
    landlord.nombre = data.nombre
    landlord.paterno = partes[0]
    landlord.materno = " ".join(partes[1:]) or None
    landlord.telefono = data.telefono
    landlord.fecha_nacimiento = data.fecha_nacimiento

    perfil = landlord.perfil or Perfil()
    perfil.ocupacion = data.occupation
    perfil.horario_actividad = data.schedule
    perfil.mascotas = data.has_pets
    landlord.perfil = perfil

    low, high = age_range_bounds(data.age_range)
    pref = landlord.preferencias or Preferencias()
    pref.ocupacion_preferida = data.tenant_occupation
    pref.horario_preferido = data.tenant_schedule
    pref.limpieza_preferida = data.tenant_cleanliness
    pref.visitas_permitidas = data.visits_allowed
    pref.mascotas_permitidas = data.pets_allowed
    pref.mascotas = data.pets_allowed in ("small", "yes")
    pref.fumar = data.smoking == "any"
    pref.edad_minima = low
    pref.edad_maxima = high
    pref.genero_preferido = data.gender_preference
    landlord.preferencias = pref

    db.commit()
    db.refresh(landlord)
    return _landlord_profile_out(landlord)


@router.post("/perfil/foto", response_model=LandlordAvatarOut)
def upload_landlord_photo(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    data = file.file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "La fotografía de perfil supera los 5 MB."
        )
    ext = detect_extension(data)
    if ext is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Selecciona una imagen válida en formato JPG, PNG o WebP.",
        )

    old_photo = landlord.foto
    new_url = save_image(data, ext, f"perfiles/{landlord.id}")
    landlord.foto = new_url
    db.commit()
    if old_photo:
        delete_image(old_photo)
    return LandlordAvatarOut(foto=new_url)


@router.delete("/perfil/foto", response_model=LandlordAvatarOut)
def delete_landlord_photo(
    db: Session = Depends(get_db),
    landlord: Usuario = Depends(require_role("ARRENDADOR")),
):
    old_photo = landlord.foto
    landlord.foto = None
    db.commit()
    if old_photo:
        delete_image(old_photo)
    return LandlordAvatarOut(foto=None)
