from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class Rol(Base):
    __tablename__ = "ROL"

    idRol: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nombreRol: Mapped[str] = mapped_column(String(30), unique=True)
    descripcionRol: Mapped[str | None] = mapped_column(String(255))
    fecha: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class UsuarioRol(Base):
    __tablename__ = "USUARIO_ROL"

    idUsuario: Mapped[int] = mapped_column(
        ForeignKey("USUARIO.ID", ondelete="CASCADE"), primary_key=True
    )
    idRol: Mapped[int] = mapped_column(ForeignKey("ROL.idRol"), primary_key=True)


class Usuario(Base):
    __tablename__ = "USUARIO"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    nombreDeUsuario: Mapped[str] = mapped_column(String(60), unique=True)
    nombre: Mapped[str] = mapped_column(String(50))
    paterno: Mapped[str] = mapped_column(String(50))
    materno: Mapped[str | None] = mapped_column(String(50))
    email: Mapped[str] = mapped_column(String(100), unique=True)
    claveDeUsuario: Mapped[str] = mapped_column(String(255))
    telefono: Mapped[str | None] = mapped_column(String(15))
    foto: Mapped[str | None] = mapped_column(String(255))
    fecha_nacimiento: Mapped[date | None] = mapped_column(Date)
    habilitado: Mapped[bool] = mapped_column(Boolean, default=True)
    bloqueado: Mapped[bool] = mapped_column(Boolean, default=False)

    roles: Mapped[list[Rol]] = relationship(secondary="USUARIO_ROL", lazy="selectin")
    perfil: Mapped["Perfil | None"] = relationship(uselist=False, cascade="all, delete-orphan")
    preferencias: Mapped["Preferencias | None"] = relationship(
        uselist=False, cascade="all, delete-orphan"
    )


class Perfil(Base):
    __tablename__ = "PERFIL"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    ocupacion: Mapped[str | None] = mapped_column(String(100))
    mascotas: Mapped[bool] = mapped_column(Boolean, default=False)
    habito_limpieza: Mapped[str | None] = mapped_column(String(50))
    frecuencia_visitas: Mapped[str | None] = mapped_column(String(50))
    horario_actividad: Mapped[str | None] = mapped_column(String(50))
    ID_usuario: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"), unique=True)


class Preferencias(Base):
    __tablename__ = "PREFERENCIAS"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    mascotas: Mapped[bool] = mapped_column(Boolean, default=False)
    edad_minima: Mapped[int | None] = mapped_column(Integer)
    edad_maxima: Mapped[int | None] = mapped_column(Integer)
    genero_preferido: Mapped[str | None] = mapped_column(String(30))
    ocupacion_preferida: Mapped[str | None] = mapped_column(String(20))
    horario_preferido: Mapped[str | None] = mapped_column(String(20))
    limpieza_preferida: Mapped[str | None] = mapped_column(String(20))
    visitas_permitidas: Mapped[str | None] = mapped_column(String(20))
    mascotas_permitidas: Mapped[str | None] = mapped_column(String(20))
    fumar: Mapped[bool | None] = mapped_column(Boolean)
    ID_usuario: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"), unique=True)


class AccionAdmin(Base):
    __tablename__ = "ACCION_ADMIN"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    accion: Mapped[str] = mapped_column(String(50))
    tipo_objetivo: Mapped[str] = mapped_column(String(30))
    id_objetivo: Mapped[int] = mapped_column(Integer)
    detalle: Mapped[str | None] = mapped_column(String(255))
    fecha: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    ID_admin: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))


class RegistroCorreo(Base):
    __tablename__ = "REGISTRO_CORREO"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    asunto: Mapped[str] = mapped_column(String(150))
    destinatario: Mapped[str] = mapped_column(String(100))
    estado_envio: Mapped[str] = mapped_column(String(10), default="PENDIENTE")
    fecha_envio: Mapped[datetime] = mapped_column(DateTime)
    ID_usuario: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))


class Habitacion(Base):
    __tablename__ = "HABITACION"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    titulo: Mapped[str] = mapped_column(String(100))
    descripcion: Mapped[str | None] = mapped_column(Text)
    precio: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    metros: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    disponibilidad: Mapped[bool] = mapped_column(Boolean, default=True)
    reglas: Mapped[str | None] = mapped_column(Text)
    serv_agua: Mapped[bool] = mapped_column(Boolean, default=False)
    serv_luz: Mapped[bool] = mapped_column(Boolean, default=False)
    serv_internet: Mapped[bool] = mapped_column(Boolean, default=False)
    serv_gas: Mapped[bool] = mapped_column(Boolean, default=False)
    calle: Mapped[str | None] = mapped_column(String(100))
    interior: Mapped[str | None] = mapped_column(String(20))
    exterior: Mapped[str | None] = mapped_column(String(20))
    colonia: Mapped[str | None] = mapped_column(String(100))
    delegacion: Mapped[str | None] = mapped_column(String(100))
    estado: Mapped[str | None] = mapped_column(String(100))
    c_p: Mapped[str | None] = mapped_column(String(10))
    ID_arrendador: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))

    arrendador: Mapped[Usuario] = relationship(lazy="joined")


class Fotografia(Base):
    __tablename__ = "FOTOGRAFIAS"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    principal: Mapped[bool] = mapped_column(Boolean, default=False)
    url_fotografias: Mapped[str] = mapped_column(String(500))
    ID_habitacion: Mapped[int] = mapped_column(ForeignKey("HABITACION.ID"))


class Solicitud(Base):
    __tablename__ = "SOLICITUD"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    estado_tramite: Mapped[str] = mapped_column(String(10), default="PENDIENTE")
    mensaje: Mapped[str | None] = mapped_column(Text)
    porcentaje: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    fecha_postulacion: Mapped[date] = mapped_column(Date)
    fecha_fin: Mapped[date | None] = mapped_column(Date)
    ID_inquilino: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))
    ID_habitacion: Mapped[int] = mapped_column(ForeignKey("HABITACION.ID"))


class Evaluacion(Base):
    __tablename__ = "EVALUACION"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    calificacion: Mapped[int] = mapped_column(Integer)
    comentarios: Mapped[str | None] = mapped_column(Text)
    fecha: Mapped[date] = mapped_column(Date)
    ID_evaluador: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))
    ID_evaluado: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))
    ID_contrato: Mapped[int] = mapped_column(ForeignKey("CONTRATO.ID"))


class Contrato(Base):
    __tablename__ = "CONTRATO"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    pago_mes: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    deposito: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    estado: Mapped[str] = mapped_column(String(10), default="ACTIVO")
    fecha_inicio: Mapped[date] = mapped_column(Date)
    fecha_fin: Mapped[date] = mapped_column(Date)
    ID_solicitud: Mapped[int] = mapped_column(ForeignKey("SOLICITUD.ID"), unique=True)


class DocumentoPdf(Base):
    __tablename__ = "DOCUMENTO_PDF"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    tipo_documento: Mapped[str] = mapped_column(String(50))
    url_archivo: Mapped[str] = mapped_column(String(255))
    fecha_generacion: Mapped[datetime] = mapped_column(DateTime)
    ID_contrato: Mapped[int] = mapped_column(ForeignKey("CONTRATO.ID"))


class TokenRecuperacion(Base):
    __tablename__ = "TOKEN_RECUPERACION"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expira: Mapped[datetime] = mapped_column(DateTime)
    usado: Mapped[bool] = mapped_column(Boolean, default=False)
    ID_usuario: Mapped[int] = mapped_column(ForeignKey("USUARIO.ID"))
