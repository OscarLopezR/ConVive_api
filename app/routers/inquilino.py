import re
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..catalogs import age_range_bounds, age_range_code
from ..database import get_db
from ..matching import (
    OCCUPATION_LABEL,
    SCHEDULE_LABEL,
    compute_match,
    norm,
    profile_complete,
)
from ..models import Evaluacion, Fotografia, Habitacion, Perfil, Preferencias, Solicitud, Usuario
from ..schemas import ApplyIn, ProfileUpdateIn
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


class ProfileOut(BaseModel):
    nombre: str
    apellidos: str
    email: str
    telefono: str | None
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


def _profile_out(user: Usuario) -> ProfileOut:
    p, pref = user.perfil, user.preferencias
    return ProfileOut(
        nombre=user.nombre,
        apellidos=" ".join(x for x in (user.paterno, user.materno) if x),
        email=user.email,
        telefono=user.telefono,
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


class LandlordDetailOut(LandlordOut):
    calificacion: float | None
    evaluaciones: int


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

    match = compute_match(tenant, room.arrendador)
    solicitud = Solicitud(
        estado_tramite="PENDIENTE",
        mensaje=data.mensaje,
        porcentaje=match.percent if match else None,
        fecha_postulacion=date.today(),
        ID_inquilino=tenant.id,
        ID_habitacion=room.id,
    )
    db.add(solicitud)
    db.commit()
    return ApplicationOut(id=solicitud.id, estado=solicitud.estado_tramite)


class RequestRoomOut(BaseModel):
    id: int
    titulo: str
    colonia: str | None
    delegacion: str | None
    precio: float
    disponible: bool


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
                Habitacion.colonia.like(like),
                Habitacion.delegacion.like(like),
                Habitacion.estado.like(like),
                Habitacion.calle.like(like),
            ]
        stmt = stmt.where(or_(*conditions))

    items: list[RoomMatchOut] = []
    for room in db.scalars(stmt).unique().all():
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
            )
        )

    if orden == "precio_asc":
        items.sort(key=lambda r: r.precio)
    elif orden == "precio_desc":
        items.sort(key=lambda r: -r.precio)
    else:
        items.sort(key=lambda r: (-r.compatibilidad, r.precio))

    return RecommendationsOut(perfil_completo=complete, total=len(items), items=items)
