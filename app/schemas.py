import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

MIN_AGE = 18
MAX_AGE = 100

NAME_RE = re.compile(r"^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+(?:[ '\-][A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+)*$")

# Los codigos coinciden con los ids que usa el front (register.ts).
RoleCode = Literal["tenant", "landlord"]
Occupation = Literal["student", "professional", "other"]
Schedule = Literal["day", "night", "mixed"]
Level = Literal["high", "medium", "low"]
PetsOwned = Literal["none", "dog", "cat", "other"]
PetPreference = Literal["no-pets", "pets-ok", "any"]
AgeRange = Literal["18-20", "20-30", "30-40", "40+", "any"]
Gender = Literal["any", "female", "male"]
TenantOccupation = Literal["any", "student", "professional"]
TenantSchedule = Literal["any", "day", "night"]
VisitsAllowed = Literal["none", "some", "many"]
PetsAllowed = Literal["no", "small", "yes"]
Smoking = Literal["no", "any"]


def validate_password_strength(value: str) -> str:
    """Minimo 8 caracteres, con mayuscula, minuscula y numero."""
    if len(value) < 8:
        raise ValueError("La contraseña debe tener al menos 8 caracteres.")
    if len(value.encode()) > 72:
        raise ValueError("La contraseña es demasiado larga (máximo 72 bytes).")
    if not re.search(r"[A-Z]", value):
        raise ValueError("La contraseña debe incluir al menos una mayúscula.")
    if not re.search(r"[a-z]", value):
        raise ValueError("La contraseña debe incluir al menos una minúscula.")
    if not re.search(r"\d", value):
        raise ValueError("La contraseña debe incluir al menos un número.")
    return value


def _clean_name(value: str, label: str) -> str:
    value = " ".join(value.split())
    if not NAME_RE.match(value):
        raise ValueError(f"{label} solo puede contener letras, espacios, guiones y apóstrofos.")
    return value


def age_on(born: date, today: date | None = None) -> int:
    today = today or date.today()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def validate_phone(v: str | None) -> str | None:
    if v is None or not v.strip():
        return None
    digits = re.sub(r"[\s\-()]", "", v)
    if not re.fullmatch(r"\d{10}", digits):
        raise ValueError("El teléfono debe tener 10 dígitos.")
    return digits


def validate_birth(v: date) -> date:
    age = age_on(v)
    if age < 0:
        raise ValueError("La fecha de nacimiento no puede ser futura.")
    if age < MIN_AGE:
        raise ValueError(f"Debes ser mayor de {MIN_AGE} años para registrarte.")
    if age > MAX_AGE:
        raise ValueError("La fecha de nacimiento no es válida.")
    return v


class RoomCreateIn(BaseModel):
    """Publicación de una habitación por un arrendador."""

    model_config = ConfigDict(extra="forbid")

    titulo: str = Field(min_length=3, max_length=100)
    descripcion: str | None = Field(default=None, max_length=1000)
    precio: Decimal = Field(gt=0, le=Decimal("1000000"), max_digits=10, decimal_places=2)
    metros: Decimal | None = Field(default=None, gt=0, le=Decimal("1000"), max_digits=6, decimal_places=2)
    reglas: str | None = Field(default=None, max_length=1000)

    serv_agua: bool = False
    serv_luz: bool = False
    serv_internet: bool = False
    serv_gas: bool = False

    calle: str = Field(min_length=1, max_length=100)
    exterior: str | None = Field(default=None, max_length=20)
    interior: str | None = Field(default=None, max_length=20)
    colonia: str = Field(min_length=1, max_length=100)
    delegacion: str = Field(min_length=1, max_length=100)
    estado: str = Field(min_length=1, max_length=100)
    c_p: str

    @field_validator(
        "titulo", "descripcion", "reglas", "calle", "exterior", "interior",
        "colonia", "delegacion", "estado",
    )
    @classmethod
    def _trim(cls, v: str | None, info) -> str | None:
        if v is None:
            return None
        v = v.strip() if "\n" in v else " ".join(v.split())
        if not v and info.field_name in ("titulo", "calle", "colonia", "delegacion", "estado"):
            raise ValueError("Este campo es obligatorio.")
        return v or None

    @field_validator("c_p")
    @classmethod
    def _postal(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"\d{5}", v):
            raise ValueError("El código postal debe tener 5 dígitos.")
        return v


class RoomUpdateIn(RoomCreateIn):
    """Edición de una habitación: los mismos datos que al publicar, más su disponibilidad."""

    disponibilidad: bool = True


CURP_RE = re.compile(r"^[A-Z]{4}\d{6}[HMX][A-Z]{5}[A-Z0-9]\d$")
CLAVE_ELECTOR_RE = re.compile(r"^[A-ZÑ0-9]{18}$")


def clean_and_validate_ine_fields(
    clave_elector: str, curp: str | None, domicilio: str
) -> tuple[str, str, str]:
    clave = re.sub(r"[\s\-]", "", (clave_elector or "").upper())
    if not CLAVE_ELECTOR_RE.match(clave):
        raise ValueError(
            "La Clave de Elector del INE debe tener exactamente 18 caracteres alfanuméricos."
        )

    curp_clean = re.sub(r"[\s\-]", "", (curp or "").upper())
    if not curp_clean or not CURP_RE.match(curp_clean):
        raise ValueError("Ingresa una CURP válida de 18 caracteres tal como aparece en tu INE.")

    dom_clean = " ".join((domicilio or "").split())
    if len(dom_clean) < 8 or len(dom_clean) > 220:
        raise ValueError("Ingresa el domicilio tal como aparece en tu INE (8 a 220 caracteres).")

    return clave, curp_clean, dom_clean


class IneDataIn(BaseModel):
    """Datos escritos de acreditación de identidad con credencial INE."""

    model_config = ConfigDict(extra="forbid")

    clave_elector: str = Field(min_length=18, max_length=22)
    curp: str = Field(min_length=18, max_length=22)
    domicilio: str = Field(min_length=8, max_length=220)

    @model_validator(mode="after")
    def _validate_all(self):
        clave, curp_c, dom = clean_and_validate_ine_fields(
            self.clave_elector, self.curp, self.domicilio
        )
        self.clave_elector = clave
        self.curp = curp_c
        self.domicilio = dom
        return self


class ContractCreateIn(BaseModel):
    """Creación de un contrato a partir de una solicitud aceptada."""

    model_config = ConfigDict(extra="forbid")

    solicitud_id: int = Field(gt=0)
    pago_mes: Decimal = Field(gt=0, le=Decimal("1000000"), max_digits=10, decimal_places=2)
    deposito: Decimal = Field(ge=0, le=Decimal("1000000"), max_digits=10, decimal_places=2)
    fecha_inicio: date
    fecha_fin: date
    dia_pago: int | None = Field(default=None, ge=1, le=28)
    testigo_1: str | None = Field(default=None, max_length=100)
    testigo_2: str | None = Field(default=None, max_length=100)
    estado: Literal["ACTIVO", "FINALIZADO", "CANCELADO"] = "ACTIVO"

    @field_validator("testigo_1", "testigo_2")
    @classmethod
    def _clean_witness(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return _clean_name(v, "El nombre del testigo")

    @model_validator(mode="after")
    def _check_dates(self):
        if self.fecha_fin <= self.fecha_inicio:
            raise ValueError("La fecha de fin debe ser posterior a la fecha de inicio.")
        return self


class ContractTermsUpdateIn(BaseModel):
    """Ajuste del día de pago mensual y testigos en un contrato."""

    model_config = ConfigDict(extra="forbid")

    dia_pago: int = Field(ge=1, le=28)
    testigo_1: str | None = Field(default=None, max_length=100)
    testigo_2: str | None = Field(default=None, max_length=100)

    @field_validator("testigo_1", "testigo_2")
    @classmethod
    def _clean_witness(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return _clean_name(v, "El nombre del testigo")


class ContractStatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    estado: Literal["FINALIZADO", "CANCELADO"]


class EvaluationCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calificacion: int = Field(ge=1, le=5)
    comentarios: str | None = Field(default=None, max_length=600)

    @field_validator("comentarios")
    @classmethod
    def _clean_comment(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mensaje: str | None = Field(default=None, max_length=500)

    @field_validator("mensaje")
    @classmethod
    def _mensaje(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


class ProfileUpdateIn(BaseModel):
    """Edicion del perfil del inquilino (el correo no se puede cambiar)."""

    model_config = ConfigDict(extra="forbid")

    nombre: str = Field(min_length=1, max_length=50)
    apellidos: str = Field(min_length=1, max_length=100)
    telefono: str | None = None
    fecha_nacimiento: date

    occupation: Occupation
    schedule: Schedule
    cleanliness: Level
    visits: Level
    has_pets: bool
    accepts_pets: bool
    age_range: AgeRange
    gender_preference: Gender

    @field_validator("nombre")
    @classmethod
    def _nombre(cls, v: str) -> str:
        return _clean_name(v, "El nombre")

    @field_validator("apellidos")
    @classmethod
    def _apellidos(cls, v: str) -> str:
        return _clean_name(v, "Los apellidos")

    @field_validator("telefono")
    @classmethod
    def _telefono(cls, v: str | None) -> str | None:
        return validate_phone(v)

    @field_validator("fecha_nacimiento")
    @classmethod
    def _birth(cls, v: date) -> date:
        return validate_birth(v)


class LandlordProfileUpdateIn(BaseModel):
    """Edición del perfil personal y preferencias de convivencia del arrendador."""

    model_config = ConfigDict(extra="forbid")

    nombre: str = Field(min_length=1, max_length=50)
    apellidos: str = Field(min_length=1, max_length=100)
    telefono: str | None = None
    fecha_nacimiento: date

    occupation: Occupation
    schedule: Schedule
    has_pets: bool = False

    tenant_occupation: TenantOccupation
    tenant_schedule: TenantSchedule
    tenant_cleanliness: Level
    visits_allowed: VisitsAllowed
    pets_allowed: PetsAllowed
    smoking: Smoking
    age_range: AgeRange = "any"
    gender_preference: Gender = "any"

    @field_validator("nombre")
    @classmethod
    def _nombre(cls, v: str) -> str:
        return _clean_name(v, "El nombre")

    @field_validator("apellidos")
    @classmethod
    def _apellidos(cls, v: str) -> str:
        return _clean_name(v, "Los apellidos")

    @field_validator("telefono")
    @classmethod
    def _telefono(cls, v: str | None) -> str | None:
        return validate_phone(v)

    @field_validator("fecha_nacimiento")
    @classmethod
    def _birth(cls, v: date) -> date:
        return validate_birth(v)


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: RoleCode
    nombre: str = Field(min_length=1, max_length=50)
    apellidos: str = Field(min_length=1, max_length=100, description="Paterno y materno juntos")
    email: EmailStr
    telefono: str | None = None
    password: str
    fecha_nacimiento: date

    # Inquilino: estilo de vida y preferencias
    occupation: Occupation | None = None
    schedule: Schedule | None = None
    cleanliness: Level | None = None
    visits: Level | None = None
    pets: PetsOwned | None = None
    pet_preference: PetPreference | None = None
    age_range: AgeRange | None = None
    gender_preference: Gender | None = None

    # Arrendador: perfil ideal de quien compartira el espacio
    tenant_occupation: TenantOccupation | None = None
    tenant_schedule: TenantSchedule | None = None
    tenant_cleanliness: Level | None = None
    visits_allowed: VisitsAllowed | None = None
    pets_allowed: PetsAllowed | None = None
    smoking: Smoking | None = None

    @field_validator("nombre")
    @classmethod
    def _nombre(cls, v: str) -> str:
        return _clean_name(v, "El nombre")

    @field_validator("apellidos")
    @classmethod
    def _apellidos(cls, v: str) -> str:
        return _clean_name(v, "Los apellidos")

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return v.lower()

    @field_validator("telefono")
    @classmethod
    def _telefono(cls, v: str | None) -> str | None:
        return validate_phone(v)

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        return validate_password_strength(v)

    @field_validator("fecha_nacimiento")
    @classmethod
    def _birth(cls, v: date) -> date:
        return validate_birth(v)

    @model_validator(mode="after")
    def _role_fields(self):
        if self.role == "tenant":
            required = ["occupation", "schedule", "cleanliness", "visits", "pets",
                        "pet_preference", "age_range", "gender_preference"]
        else:
            required = ["tenant_occupation", "tenant_schedule", "tenant_cleanliness",
                        "visits_allowed", "pets_allowed", "smoking"]
        missing = [f for f in required if getattr(self, f) is None]
        if missing:
            raise ValueError(f"Faltan datos de estilo de vida: {', '.join(missing)}.")
        return self


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=72)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return v.lower()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nombreDeUsuario: str
    nombre: str
    paterno: str
    materno: str | None
    email: EmailStr
    telefono: str | None
    foto: str | None = None
    roles: list[str]


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class ForgotIn(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return v.lower()


class ResetIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str

    @field_validator("password")
    @classmethod
    def _password(cls, v: str) -> str:
        return validate_password_strength(v)


class MessageOut(BaseModel):
    message: str
