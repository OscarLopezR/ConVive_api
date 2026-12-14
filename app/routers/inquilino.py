import re
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..catalogs import age_range_bounds, age_range_code
from ..config import settings
from ..database import get_db
from ..email_service import deliver_new_application_email, new_application_subject
from ..matching import (
    OCCUPATION_LABEL,
    SCHEDULE_LABEL,
    compute_match,
    norm,
    profile_complete,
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
    build_contract_pdf,
    contract_months_count,
    load_contract_extras,
    resolve_private_pdf,
    save_contract_extras,
    save_private_ine_record,
    save_private_pdf,
    save_user_ine,
)
from ..schemas import (
    ApplyIn,
    EvaluationCreateIn,
    IneDataIn,
    ProfileUpdateIn,
)
from ..storage import MAX_IMAGE_BYTES, delete_image, detect_extension, save_image
from .auth import require_role

router = APIRouter(prefix="/inquilino", tags=["inquilino"])

# Por debajo de este porcentaje no se recomienda la habitación.
MIN_COMPATIBILITY = 50.0


class LandlordOut(BaseModel):
    nombre: str
    ocupacion: str | None
    horario: str | None


class RoomMatchOut(BaseModel):
    id: int
    titulo: str
    colonia: str | None
    delegacion: str | None
    estado: str | None
    metros: float | None
    servicios: list[str]
    precio: float
    compatibilidad: float
    coincidencias: list[str]
    arrendador: LandlordOut
    foto_principal: str | None = None
    estado_solicitud: str | None = None


class ProfileOut(BaseModel):
    nombre: str
    apellidos: str
    email: str
    telefono: str | None
    foto: str | None
    fecha_nacimiento: date | None
    occupation: str | None
    schedule: str | None
    cleanliness: str | None
    visits: str | None
    has_pets: bool
    accepts_pets: bool
    age_range: str
    gender_preference: str
    perfil_completo: bool


class AvatarOut(BaseModel):
    foto: str | None


def _profile_out(user: Usuario) -> ProfileOut:
    p, pref = user.perfil, user.preferencias
    return ProfileOut(
        nombre=user.nombre,
        apellidos=" ".join(x for x in (user.paterno, user.materno) if x),
        email=user.email,
        telefono=user.telefono,
        foto=user.foto,
        fecha_nacimiento=user.fecha_nacimiento,
        occupation=norm(p.ocupacion) if p else None,
        schedule=norm(p.horario_actividad) if p else None,
        cleanliness=norm(p.habito_limpieza) if p else None,
        visits=norm(p.frecuencia_visitas) if p else None,
        has_pets=bool(p and p.mascotas),
        accepts_pets=bool(pref and pref.mascotas),
        age_range=age_range_code(pref.edad_minima, pref.edad_maxima) if pref else "any",
        gender_preference=(pref.genero_preferido if pref and pref.genero_preferido else "any"),
        perfil_completo=profile_complete(user),
    )


class RecommendationsOut(BaseModel):
    perfil_completo: bool
    total: int
    items: list[RoomMatchOut]


def _services(room: Habitacion) -> list[str]:
    pairs = [
        (room.serv_agua, "Agua"),
        (room.serv_luz, "Luz"),
        (room.serv_internet, "Internet"),
        (room.serv_gas, "Gas"),
    ]
    return [label for on, label in pairs if on]


def _landlord_out(landlord: Usuario) -> LandlordOut:
    perfil = landlord.perfil
    occupation = schedule = None
    if perfil:
        key = norm(perfil.ocupacion)
        occupation = OCCUPATION_LABEL.get(key, perfil.ocupacion)
        schedule = SCHEDULE_LABEL.get(norm(perfil.horario_actividad))
    return LandlordOut(nombre=landlord.nombre, ocupacion=occupation, horario=schedule)


class ReviewOut(BaseModel):
    id: int
    autor: str
    calificacion: int
    comentarios: str | None
    fecha: date


class LandlordDetailOut(LandlordOut):
    calificacion: float | None
    evaluaciones: int
    resenas: list[ReviewOut] = []


class CriterionOut(BaseModel):
    label: str
    estado: Literal["match", "partial", "mismatch"]


class ApplicationOut(BaseModel):
    id: int
    estado: str


class RoomDetailOut(BaseModel):
    id: int
    titulo: str
    descripcion: str | None
    reglas: str | None
    precio: float
    metros: float | None
    servicios: list[str]
    colonia: str | None
    delegacion: str | None
    estado: str | None
    c_p: str | None
    fotos: list[str]
    compatibilidad: float | None
    criterios: list[CriterionOut]
    arrendador: LandlordDetailOut
    solicitud: ApplicationOut | None
    perfil_completo: bool


ACTIVE_STATES = ("PENDIENTE", "ACEPTADA")


def _available_room(db: Session, room_id: int) -> Habitacion:
    room = db.get(Habitacion, room_id)
    landlord = room.arrendador if room else None
    if (
        room is None
        or not room.disponibilidad
        or not landlord.habilitado
        or landlord.bloqueado
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "La habitación no está disponible.")
    return room


def _active_application(db: Session, tenant: Usuario, room_id: int) -> Solicitud | None:
    return db.scalars(
        select(Solicitud)
        .where(
            Solicitud.ID_inquilino == tenant.id,
            Solicitud.ID_habitacion == room_id,
            Solicitud.estado_tramite.in_(ACTIVE_STATES),
        )
        .order_by(Solicitud.id.desc())
    ).first()


@router.get("/habitaciones/{room_id}", response_model=RoomDetailOut)
def room_detail(
    room_id: int,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    room = _available_room(db, room_id)
    landlord = room.arrendador
    match = compute_match(tenant, landlord)

    photos = db.scalars(
        select(Fotografia.url_fotografias)
        .where(Fotografia.ID_habitacion == room.id)
        .order_by(Fotografia.principal.desc(), Fotografia.id)
    ).all()
    avg, total = db.execute(
        select(func.avg(Evaluacion.calificacion), func.count(Evaluacion.id)).where(
            Evaluacion.ID_evaluado == landlord.id
        )
    ).one()
    review_rows = db.execute(
        select(Evaluacion, Usuario)
        .join(Usuario, Usuario.id == Evaluacion.ID_evaluador)
        .where(Evaluacion.ID_evaluado == landlord.id)
        .order_by(Evaluacion.fecha.desc(), Evaluacion.id.desc())
        .limit(10)
    ).all()
    resenas = [
        ReviewOut(
            id=ev.id,
            autor=f"{autor.nombre} {autor.paterno[0]}." if autor.paterno else autor.nombre,
            calificacion=ev.calificacion,
            comentarios=ev.comentarios,
            fecha=ev.fecha,
        )
        for ev, autor in review_rows
    ]
    application = _active_application(db, tenant, room.id)
    base = _landlord_out(landlord)

    return RoomDetailOut(
        id=room.id,
        titulo=room.titulo,
        descripcion=room.descripcion,
        reglas=room.reglas,
        precio=float(room.precio),
        metros=float(room.metros) if room.metros is not None else None,
        servicios=_services(room),
        colonia=room.colonia,
        delegacion=room.delegacion,
        estado=room.estado,
        c_p=room.c_p,
        fotos=list(photos),
        compatibilidad=match.percent if match else None,
        criterios=[
            CriterionOut(
                label=label,
                estado="match" if score >= 1 else "partial" if score > 0 else "mismatch",
            )
            for label, score in (match.criteria if match else [])
        ],
        arrendador=LandlordDetailOut(
            **base.model_dump(),
            calificacion=round(float(avg), 1) if avg is not None else None,
            evaluaciones=total,
            resenas=resenas,
        ),
        solicitud=ApplicationOut(id=application.id, estado=application.estado_tramite)
        if application
        else None,
        perfil_completo=profile_complete(tenant),
    )


@router.post(
    "/habitaciones/{room_id}/solicitud",
    response_model=ApplicationOut,
    status_code=status.HTTP_201_CREATED,
)
def apply_to_room(
    room_id: int,
    data: ApplyIn,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    room = _available_room(db, room_id)
    if not profile_complete(tenant):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Completa tu perfil antes de postularte."
        )
    if _active_application(db, tenant, room.id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Ya tienes una solicitud activa para esta habitación."
        )

    landlord = room.arrendador
    match = compute_match(tenant, landlord)
    solicitud = Solicitud(
        estado_tramite="PENDIENTE",
        mensaje=data.mensaje,
        porcentaje=match.percent if match else None,
        fecha_postulacion=date.today(),
        ID_inquilino=tenant.id,
        ID_habitacion=room.id,
    )
    db.add(solicitud)

    tenant_full = " ".join(x for x in (tenant.nombre, tenant.paterno, tenant.materno) if x)
    registro: RegistroCorreo | None = None
    if landlord is not None and landlord.email:
        registro = RegistroCorreo(
            asunto=new_application_subject(tenant.nombre, room.titulo),
            destinatario=landlord.email[:100],
            estado_envio="PENDIENTE",
            fecha_envio=datetime.utcnow(),
            ID_usuario=landlord.id,
        )
        db.add(registro)

    db.commit()

    if registro is not None and landlord is not None:
        base_url = settings.FRONTEND_URL.rstrip("/")
        background.add_task(
            deliver_new_application_email,
            registro_id=registro.id,
            to=landlord.email,
            subject=registro.asunto,
            landlord_name=landlord.nombre,
            tenant_name=tenant_full,
            room_title=room.titulo,
            room_price=float(room.precio),
            compatibility=match.percent if match else None,
            message=data.mensaje,
            action_url=f"{base_url}/arrendador/solicitudes/{solicitud.id}",
        )

    return ApplicationOut(id=solicitud.id, estado=solicitud.estado_tramite)


class RequestRoomOut(BaseModel):
    id: int
    titulo: str
    colonia: str | None
    delegacion: str | None
    precio: float
    disponible: bool
    foto_principal: str | None = None


def _main_photos_map(db: Session, room_ids: list[int]) -> dict[int, str]:
    if not room_ids:
        return {}
    photos: dict[int, str] = {}
    for p in db.scalars(
        select(Fotografia)
        .where(Fotografia.ID_habitacion.in_(room_ids))
        .order_by(Fotografia.principal.desc(), Fotografia.id)
    ).all():
        photos.setdefault(p.ID_habitacion, p.url_fotografias)
    return photos


class RequestOut(BaseModel):
    id: int
    estado: str
    mensaje: str | None
    porcentaje: float | None
    fecha_postulacion: date
    fecha_fin: date | None
    habitacion: RequestRoomOut
    arrendador: str


class RequestsOut(BaseModel):
    items: list[RequestOut]
    conteos: dict[str, int]


REQUEST_STATES = ("PENDIENTE", "ACEPTADA", "RECHAZADA", "CANCELADA")


@router.get("/solicitudes", response_model=RequestsOut)
def my_requests(
    estado: Literal["PENDIENTE", "ACEPTADA", "RECHAZADA", "CANCELADA"] | None = None,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    rows = (
        db.execute(
            select(Solicitud, Habitacion)
            .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
            .where(Solicitud.ID_inquilino == tenant.id)
            .order_by(Solicitud.id.desc())
        )
        .unique()
        .all()
    )

    counts = {state: 0 for state in REQUEST_STATES}
    items: list[RequestOut] = []
    photo_map = _main_photos_map(db, [room.id for _, room in rows])
    for solicitud, room in rows:
        counts[solicitud.estado_tramite] = counts.get(solicitud.estado_tramite, 0) + 1
        if estado and solicitud.estado_tramite != estado:
            continue
        landlord = room.arrendador
        items.append(
            RequestOut(
                id=solicitud.id,
                estado=solicitud.estado_tramite,
                mensaje=solicitud.mensaje,
                porcentaje=float(solicitud.porcentaje) if solicitud.porcentaje is not None else None,
                fecha_postulacion=solicitud.fecha_postulacion,
                fecha_fin=solicitud.fecha_fin,
                habitacion=RequestRoomOut(
                    id=room.id,
                    titulo=room.titulo,
                    colonia=room.colonia,
                    delegacion=room.delegacion,
                    precio=float(room.precio),
                    disponible=bool(room.disponibilidad and landlord.habilitado and not landlord.bloqueado),
                    foto_principal=photo_map.get(room.id),
                ),
                arrendador=landlord.nombre,
            )
        )
    return RequestsOut(items=items, conteos=counts)


@router.post("/solicitudes/{request_id}/cancelar", response_model=ApplicationOut)
def cancel_request(
    request_id: int,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    solicitud = db.get(Solicitud, request_id)
    # Una solicitud ajena responde igual que una inexistente.
    if solicitud is None or solicitud.ID_inquilino != tenant.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solicitud no encontrada.")
    if solicitud.estado_tramite != "PENDIENTE":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Solo puedes cancelar solicitudes pendientes."
        )
    solicitud.estado_tramite = "CANCELADA"
    solicitud.fecha_fin = date.today()
    db.commit()
    return ApplicationOut(id=solicitud.id, estado=solicitud.estado_tramite)


@router.get("/perfil", response_model=ProfileOut)
def get_profile(tenant: Usuario = Depends(require_role("INQUILINO"))):
    return _profile_out(tenant)


@router.put("/perfil", response_model=ProfileOut)
def update_profile(
    data: ProfileUpdateIn,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    partes = data.apellidos.split()
    tenant.nombre = data.nombre
    tenant.paterno = partes[0]
    tenant.materno = " ".join(partes[1:]) or None
    tenant.telefono = data.telefono
    tenant.fecha_nacimiento = data.fecha_nacimiento

    perfil = tenant.perfil or Perfil()
    perfil.ocupacion = data.occupation
    perfil.horario_actividad = data.schedule
    perfil.habito_limpieza = data.cleanliness
    perfil.frecuencia_visitas = data.visits
    perfil.mascotas = data.has_pets
    tenant.perfil = perfil

    low, high = age_range_bounds(data.age_range)
    pref = tenant.preferencias or Preferencias()
    pref.mascotas = data.accepts_pets
    pref.edad_minima = low
    pref.edad_maxima = high
    pref.genero_preferido = data.gender_preference
    tenant.preferencias = pref

    db.commit()
    db.refresh(tenant)
    return _profile_out(tenant)


@router.post("/perfil/foto", response_model=AvatarOut)
def upload_profile_photo(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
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

    old_photo = tenant.foto
    new_url = save_image(data, ext, f"perfiles/{tenant.id}")
    tenant.foto = new_url
    db.commit()
    if old_photo:
        delete_image(old_photo)
    return AvatarOut(foto=new_url)


@router.delete("/perfil/foto", response_model=AvatarOut)
def delete_profile_photo(
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    old_photo = tenant.foto
    tenant.foto = None
    db.commit()
    if old_photo:
        delete_image(old_photo)
    return AvatarOut(foto=None)


@router.get("/recomendaciones", response_model=RecommendationsOut)
def recommendations(
    ubicacion: str | None = Query(default=None, max_length=100, description="Colonias separadas por coma o 'y'"),
    presupuesto_max: float | None = Query(default=None, ge=0),
    orden: Literal["compatibilidad", "precio_asc", "precio_desc"] = "compatibilidad",
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    complete = profile_complete(tenant)

    stmt = (
        select(Habitacion)
        .join(Usuario, Usuario.id == Habitacion.ID_arrendador)
        .where(
            Habitacion.disponibilidad.is_(True),
            Usuario.habilitado.is_(True),
            Usuario.bloqueado.is_(False),
        )
    )
    if presupuesto_max is not None:
        stmt = stmt.where(Habitacion.precio <= presupuesto_max)

    terms = [t.strip() for t in re.split(r",|\sy\s", ubicacion or "") if t.strip()]
    if terms:
        conditions = []
        for term in terms:
            like = f"%{term}%"
            conditions += [
                Habitacion.colonia.ilike(like),
                Habitacion.delegacion.ilike(like),
                Habitacion.estado.ilike(like),
                Habitacion.calle.ilike(like),
            ]
        stmt = stmt.where(or_(*conditions))

    rooms = db.scalars(stmt).unique().all()
    room_ids = [r.id for r in rooms]
    photo_map = _main_photos_map(db, room_ids)
    applied_map: dict[int, str] = {}
    if room_ids:
        for sol in db.scalars(
            select(Solicitud)
            .where(
                Solicitud.ID_inquilino == tenant.id,
                Solicitud.ID_habitacion.in_(room_ids),
                Solicitud.estado_tramite.in_(ACTIVE_STATES),
            )
            .order_by(Solicitud.id)
        ).all():
            applied_map[sol.ID_habitacion] = sol.estado_tramite

    items: list[RoomMatchOut] = []
    for room in rooms:
        match = compute_match(tenant, room.arrendador)
        if match is None or match.percent < MIN_COMPATIBILITY:
            continue
        items.append(
            RoomMatchOut(
                id=room.id,
                titulo=room.titulo,
                colonia=room.colonia,
                delegacion=room.delegacion,
                estado=room.estado,
                metros=float(room.metros) if room.metros is not None else None,
                servicios=_services(room),
                precio=float(room.precio),
                compatibilidad=match.percent,
                coincidencias=match.reasons[:3],
                arrendador=_landlord_out(room.arrendador),
                foto_principal=photo_map.get(room.id),
                estado_solicitud=applied_map.get(room.id),
            )
        )

    if orden == "precio_asc":
        items.sort(key=lambda r: r.precio)
    elif orden == "precio_desc":
        items.sort(key=lambda r: -r.precio)
    else:
        items.sort(key=lambda r: (-r.compatibilidad, r.precio))

    return RecommendationsOut(perfil_completo=complete, total=len(items), items=items)



# ---------------------------------------------------------------------------
# Contratos del inquilino, descarga privada de PDF y evaluación al arrendador
# ---------------------------------------------------------------------------

TENANT_CONTRACT_STATES = ("ACTIVO", "FINALIZADO", "CANCELADO")


class TenantDocumentOut(BaseModel):
    id: int
    tipo_documento: str
    fecha_generacion: datetime


class ReceivedEvaluationOut(BaseModel):
    calificacion: int
    comentarios: str | None
    fecha: date
    evaluador_nombre: str


class TenantContractOut(BaseModel):
    id: int
    solicitud_id: int
    estado: str
    pago_mes: float
    deposito: float
    fecha_inicio: date
    fecha_fin: date
    dia_pago: int
    meses_vigencia: int
    arrendador_id: int
    arrendador_nombre: str
    arrendador_email: str
    arrendador_telefono: str | None
    habitacion_id: int
    habitacion_titulo: str
    direccion_completa: str
    ubicacion: str
    servicios: list[str]
    reglas: str | None
    documentos: list[TenantDocumentOut]
    evaluado_por_mi: bool
    mi_calificacion: int | None
    mi_comentario: str | None = None
    evaluacion_recibida: ReceivedEvaluationOut | None = None
    mi_ine_verificado: bool
    mi_clave_elector: str | None
    mi_curp: str | None
    mi_domicilio_ine: str | None
    arrendador_ine_verificado: bool


class TenantContractsListOut(BaseModel):
    items: list[TenantContractOut]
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
    parts = [
        street,
        room.colonia,
        room.delegacion,
        room.estado,
        f"C.P. {room.c_p}" if room.c_p else None,
    ]
    return ", ".join(p for p in parts if p) or room.titulo


def _ensure_tenant_contract_pdf(
    db: Session,
    contrato: Contrato,
    room: Habitacion,
    landlord: Usuario,
    tenant: Usuario,
    *,
    force_regenerate: bool = False,
) -> DocumentoPdf:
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
        servicios=_services(room),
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


def _own_tenant_contract_bundle(
    db: Session, tenant: Usuario, contract_id: int
) -> tuple[Contrato, Solicitud, Habitacion, Usuario]:
    row = (
        db.execute(
            select(Contrato, Solicitud, Habitacion)
            .join(Solicitud, Solicitud.id == Contrato.ID_solicitud)
            .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
            .where(Contrato.id == contract_id)
        )
        .unique()
        .first()
    )
    if row is None or row[1].ID_inquilino != tenant.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contrato no encontrado.")
    contrato, solicitud, room = row
    return contrato, solicitud, room, room.arrendador


@router.get("/contratos", response_model=TenantContractsListOut)
def tenant_contracts(
    estado: Literal["ACTIVO", "FINALIZADO", "CANCELADO"] | None = Query(default=None),
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    rows = (
        db.execute(
            select(Contrato, Solicitud, Habitacion)
            .join(Solicitud, Solicitud.id == Contrato.ID_solicitud)
            .join(Habitacion, Habitacion.id == Solicitud.ID_habitacion)
            .where(Solicitud.ID_inquilino == tenant.id)
            .order_by(Contrato.id.desc())
        )
        .unique()
        .all()
    )

    contract_ids = [c.id for c, _, _ in rows]
    docs_by_contract: dict[int, list[TenantDocumentOut]] = {}
    my_eval_by_contract: dict[int, Evaluacion] = {}
    received_eval_by_contract: dict[int, ReceivedEvaluationOut] = {}
    if contract_ids:
        for d in db.scalars(
            select(DocumentoPdf)
            .where(DocumentoPdf.ID_contrato.in_(contract_ids))
            .order_by(DocumentoPdf.id.desc())
        ).all():
            docs_by_contract.setdefault(d.ID_contrato, []).append(
                TenantDocumentOut(
                    id=d.id,
                    tipo_documento=d.tipo_documento,
                    fecha_generacion=d.fecha_generacion,
                )
            )
        for ev in db.scalars(
            select(Evaluacion).where(
                Evaluacion.ID_contrato.in_(contract_ids),
                Evaluacion.ID_evaluador == tenant.id,
            )
        ).all():
            my_eval_by_contract[ev.ID_contrato] = ev

        for ev, evaluator in db.execute(
            select(Evaluacion, Usuario)
            .join(Usuario, Usuario.id == Evaluacion.ID_evaluador)
            .where(
                Evaluacion.ID_contrato.in_(contract_ids),
                Evaluacion.ID_evaluado == tenant.id,
            )
        ).all():
            received_eval_by_contract[ev.ID_contrato] = ReceivedEvaluationOut(
                calificacion=ev.calificacion,
                comentarios=ev.comentarios,
                fecha=ev.fecha,
                evaluador_nombre=f"{evaluator.nombre} {evaluator.paterno}",
            )

    counts = {st: 0 for st in TENANT_CONTRACT_STATES}
    items: list[TenantContractOut] = []

    for contrato, solicitud, room in rows:
        counts[contrato.estado] = counts.get(contrato.estado, 0) + 1
        if estado and contrato.estado != estado:
            continue
        landlord = room.arrendador
        docs = docs_by_contract.get(contrato.id)
        if not docs:
            docs = [
                TenantDocumentOut(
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
        inq_ine = extras.inquilino_ine or CitizenIneData()
        arr_ine = extras.arrendador_ine or CitizenIneData()

        loc = " · ".join(p for p in (room.colonia, room.delegacion, room.estado) if p)
        my_ev = my_eval_by_contract.get(contrato.id)
        items.append(
            TenantContractOut(
                id=contrato.id,
                solicitud_id=solicitud.id,
                estado=contrato.estado,
                pago_mes=float(contrato.pago_mes),
                deposito=float(contrato.deposito),
                fecha_inicio=contrato.fecha_inicio,
                fecha_fin=contrato.fecha_fin,
                dia_pago=extras.dia_pago,
                meses_vigencia=contract_months_count(contrato.fecha_inicio, contrato.fecha_fin),
                arrendador_id=landlord.id,
                arrendador_nombre=" ".join(
                    x for x in (landlord.nombre, landlord.paterno, landlord.materno) if x
                ),
                arrendador_email=landlord.email,
                arrendador_telefono=landlord.telefono,
                habitacion_id=room.id,
                habitacion_titulo=room.titulo,
                direccion_completa=_full_address(room),
                ubicacion=loc,
                servicios=_services(room),
                reglas=room.reglas,
                documentos=docs,
                evaluado_por_mi=my_ev is not None,
                mi_calificacion=my_ev.calificacion if my_ev else None,
                mi_comentario=my_ev.comentarios if my_ev else None,
                evaluacion_recibida=received_eval_by_contract.get(contrato.id),
                mi_ine_verificado=bool(inq_ine.verificado and inq_ine.clave_elector),
                mi_clave_elector=inq_ine.clave_elector or None,
                mi_curp=inq_ine.curp or None,
                mi_domicilio_ine=inq_ine.domicilio or None,
                arrendador_ine_verificado=bool(arr_ine.verificado and arr_ine.clave_elector),
            )
        )

    return TenantContractsListOut(items=items, conteos=counts)


@router.post("/contratos/{contract_id}/ine", response_model=ApplicationOut)
def register_tenant_ine(
    contract_id: int,
    data: IneDataIn,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    contrato, _, room, landlord = _own_tenant_contract_bundle(db, tenant, contract_id)

    ine_data = CitizenIneData(
        clave_elector=data.clave_elector,
        curp=data.curp,
        domicilio=data.domicilio,
        verificado=True,
        fecha_verificacion=datetime.utcnow().isoformat(timespec="seconds"),
    )
    save_user_ine(tenant.id, ine_data)
    rel_record = save_private_ine_record(ine_data, contrato.id, "inquilino")

    ine_doc = db.scalars(
        select(DocumentoPdf).where(
            DocumentoPdf.ID_contrato == contrato.id,
            DocumentoPdf.tipo_documento.in_(
                ("Acreditación INE Inquilino", "Identificación INE Inquilino")
            ),
        )
    ).first()
    if ine_doc is None:
        db.add(
            DocumentoPdf(
                tipo_documento="Acreditación INE Inquilino",
                url_archivo=rel_record,
                fecha_generacion=datetime.utcnow(),
                ID_contrato=contrato.id,
            )
        )
    else:
        ine_doc.tipo_documento = "Acreditación INE Inquilino"
        ine_doc.url_archivo = rel_record
        ine_doc.fecha_generacion = datetime.utcnow()

    extras = load_contract_extras(
        contrato.id,
        default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
        landlord_id=landlord.id,
        tenant_id=tenant.id,
    )
    extras.inquilino_ine = ine_data
    save_contract_extras(contrato.id, extras)
    db.commit()

    if extras.arrendador_ine and extras.arrendador_ine.verificado and extras.arrendador_ine.clave_elector:
        _ensure_tenant_contract_pdf(db, contrato, room, landlord, tenant, force_regenerate=True)
    return ApplicationOut(id=contrato.id, estado="INE_VERIFICADO")


@router.get("/contratos/{contract_id}/pdf")
def download_tenant_contract_pdf(
    contract_id: int,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    contrato, _, room, landlord = _own_tenant_contract_bundle(db, tenant, contract_id)
    extras = load_contract_extras(
        contrato.id,
        default_dia_pago=min(28, max(1, contrato.fecha_inicio.day)),
        landlord_id=landlord.id,
        tenant_id=tenant.id,
    )
    faltantes: list[str] = []
    if not (extras.inquilino_ine and extras.inquilino_ine.verificado and extras.inquilino_ine.clave_elector):
        faltantes.append("Inquilino")
    if not (extras.arrendador_ine and extras.arrendador_ine.verificado and extras.arrendador_ine.clave_elector):
        faltantes.append("Arrendador")
    if faltantes:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Para descargar el contrato es obligatorio que ambas partes acrediten los datos de su INE (falta: {', '.join(faltantes)}).",
        )

    doc = _ensure_tenant_contract_pdf(
        db, contrato, room, landlord, tenant, force_regenerate=True
    )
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
    response_model=ApplicationOut,
    status_code=status.HTTP_201_CREATED,
)
def evaluate_landlord(
    contract_id: int,
    data: EvaluationCreateIn,
    db: Session = Depends(get_db),
    tenant: Usuario = Depends(require_role("INQUILINO")),
):
    contrato, _, _, landlord = _own_tenant_contract_bundle(db, tenant, contract_id)
    already = db.scalar(
        select(Evaluacion.id).where(
            Evaluacion.ID_contrato == contrato.id,
            Evaluacion.ID_evaluador == tenant.id,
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
        ID_evaluador=tenant.id,
        ID_evaluado=landlord.id,
        ID_contrato=contrato.id,
    )
    db.add(ev)
    db.commit()
    return ApplicationOut(id=ev.id, estado="REGISTRADA")
