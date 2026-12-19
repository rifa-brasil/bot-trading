import os
import math
import sqlite3
import shutil
import uuid
import asyncio
import re
import calendar
from io import BytesIO
from html import escape
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo
from openpyxl import Workbook
from datetime import datetime, timedelta, timezone

from aiohttp import web
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    InputFile,
)
from telegram.constants import ChatType
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    filters,
)

# =========================================================
# CONFIGURACIÓN
# =========================================================

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
ADMIN_TELEGRAM_ID = int(os.getenv("ADMIN_TELEGRAM_ID", "0") or "0")

# Wallet TRC20/USDT que recibirán los depósitos.
# CONFIGÚRALA EN RENDER COMO VARIABLE DE ENTORNO.
USDT_TRC20_ADDRESS = os.getenv("USDT_TRC20_ADDRESS", "").strip()

DB_FILE = "database.db"
BACKUP_DIR = "backups"

# Plan de prueba/configurable.
# No representa una promesa de rentabilidad: son parámetros del sistema.
PLAN_NAME = os.getenv("PLAN_NAME", "Plan Inicial")
DAILY_RATE = 0.005  # Tasa histórica/base; los pagos diarios reales se seleccionan manualmente.
DAILY_QUOTA_OPTIONS = [0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00]
DAILY_QUOTA_LABELS = {
    0.25: "0,25%", 0.30: "0,30%", 0.35: "0,35%", 0.40: "0,40%",
    0.45: "0,45%", 0.50: "0,50%", 0.55: "0,55%", 0.60: "0,60%",
    0.65: "0,65%", 0.70: "0,70%", 0.75: "0,75%", 0.80: "0,80%",
    0.85: "0,85%", 0.90: "0,90%", 0.95: "0,95%", 1.00: "1,00%",
}
BACKUP_TIME = os.getenv("BACKUP_TIME", "08:00").strip()
BACKUP_TIMEZONE = os.getenv("BACKUP_TIMEZONE", "America/Sao_Paulo").strip()
# Canales opcionales de anuncios. Admite ID numérico (-100...) o @nombrepublico.
INVESTMENT_CHANNEL_ID = os.getenv("INVESTMENT_CHANNEL_ID", "").strip() or "@inversiones_invest_trading"
WITHDRAWAL_CHANNEL_ID = os.getenv("WITHDRAWAL_CHANNEL_ID", "").strip() or "@retiros_invest_trading"
TARGET_MULTIPLIER = float(os.getenv("TARGET_MULTIPLIER", "2.0"))
MIN_INVESTMENT = 50.0  # inversión mínima: 50 USDT
MIN_WITHDRAWAL = 15.0  # retiro mínimo: 15 USDT
WITHDRAWAL_FEE_RATE = 0.03  # comisión de retiro: 3%
WITHDRAWAL_INTERVAL_DAYS = 7
REFERRAL_BONUS_FIRST_RATE = float(os.getenv("REFERRAL_BONUS_FIRST_RATE", "0.03") or "0.03")
REFERRAL_BONUS_SECOND_RATE = float(os.getenv("REFERRAL_BONUS_SECOND_RATE", "0.015") or "0.015")
REFERRAL_MULTILEVEL_BONUS_RATE = 0.001  # 0,1% del primer plan invertido, niveles descendientes 5-15 relativos al beneficiario.
# Compatibilidad: el porcentaje histórico principal queda apuntando al primero.
REFERRAL_BONUS_RATE = REFERRAL_BONUS_FIRST_RATE
ADMIN_WALLET_URL = os.getenv("ADMIN_WALLET_URL", "").strip()
TRONSCAN_TX_URL = "https://tronscan.org/#/transaction/"
PROFIT_TIMEZONE = os.getenv("PROFIT_TIMEZONE", "America/Sao_Paulo").strip()
IMAGES_DIR = Path(__file__).resolve().parent / "images"
WELCOME_IMAGE = IMAGES_DIR / "bienvenida.jpg"
LOCK_IMAGE = IMAGES_DIR / "bot bloqueado.jpg"
UNLOCK_IMAGE = IMAGES_DIR / "bot operativo.jpg"
WITHDRAW_SENT_IMAGE = IMAGES_DIR / "retiro enviado.jpg"
USDT_ICON_IMAGE = IMAGES_DIR / "usdt_trc20_icon.png"
USER_GUIDE_PDF = Path(__file__).resolve().parent / "Guia de Usuario del bot de Inversion.pdf"

# Usuarios y ganancias acreditadas en la última ejecución manual.
# Se utiliza para enviar una sola notificación por usuario, aunque tenga varias inversiones.
LAST_DAILY_PROFITS = {}
MAX_INVESTMENT = float(os.getenv("MAX_INVESTMENT", "1000000"))

# Planes de inversión disponibles. El monto del plan queda definido por el botón.
INVESTMENT_PLANS = [50, 100, 120, 150, 200, 250, 300, 350, 500, 650, 750, 900, 1000, 1500, 2000]

# Estados de conversación
DEP_AMOUNT, DEP_TX, DEP_PHOTO = range(3)
WITHDRAW_AMOUNT, WITHDRAW_ADDRESS = range(3, 5)

# =========================================================
# WEB SERVER PARA RENDER
# =========================================================

async def handle_web(request):
    return web.Response(text="Bot de Inversión activo y en línea.")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_web)

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.environ.get("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    print(f"🌐 Servidor web corriendo en el puerto {port}")


# =========================================================
# BASE DE DATOS
# =========================================================

def db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def init_db():
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER UNIQUE NOT NULL,
            nombre TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL DEFAULT '',
            saldo REAL NOT NULL DEFAULT 0,
            invertido REAL NOT NULL DEFAULT 0,
            ganancias REAL NOT NULL DEFAULT 0,
            total_depositado REAL NOT NULL DEFAULT 0,
            total_retirado REAL NOT NULL DEFAULT 0,
            codigo_referido TEXT UNIQUE,
            referido_por TEXT,
            fecha_registro TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            telefono TEXT NOT NULL DEFAULT '',
            pais TEXT NOT NULL DEFAULT '',
            wallet_retiro TEXT NOT NULL DEFAULT '',
            registro_completo INTEGER NOT NULL DEFAULT 0
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS depositos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL,
            monto REAL NOT NULL,
            tx_hash TEXT NOT NULL DEFAULT '',
            foto_file_id TEXT NOT NULL DEFAULT '',
            estado TEXT NOT NULL DEFAULT 'pendiente',
            fecha TEXT NOT NULL,
            fecha_revision TEXT,
            revisado_por INTEGER,
            plan_monto REAL NOT NULL DEFAULT 0,
            inversion_id INTEGER
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS retiros (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL,
            monto REAL NOT NULL,
            direccion TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'pendiente',
            fecha TEXT NOT NULL,
            fecha_revision TEXT,
            revisado_por INTEGER
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS inversiones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            capital REAL NOT NULL,
            ganancia_acumulada REAL NOT NULL DEFAULT 0,
            tasa_diaria REAL NOT NULL,
            multiplicador_objetivo REAL NOT NULL,
            estado TEXT NOT NULL DEFAULT 'activa',
            fecha_inicio TEXT NOT NULL,
            ultimo_calculo TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS movimientos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL,
            tipo TEXT NOT NULL,
            monto REAL NOT NULL DEFAULT 0,
            descripcion TEXT NOT NULL DEFAULT '',
            fecha TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS referidos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referido_id INTEGER NOT NULL,
            referidor_id INTEGER NOT NULL,
            nivel INTEGER NOT NULL DEFAULT 1,
            bono REAL NOT NULL DEFAULT 0,
            fecha TEXT NOT NULL,
            UNIQUE(referido_id, referidor_id)
        )
    """)

    # Bonificaciones multinivel: una sola acreditación por usuario referido y beneficiario.
    # Esta tabla se crea automáticamente sin alterar las tablas ni los registros existentes.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bonos_multinivel (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referido_id INTEGER NOT NULL,
            beneficiario_id INTEGER NOT NULL,
            inversion_id INTEGER NOT NULL,
            monto REAL NOT NULL DEFAULT 0,
            fecha TEXT NOT NULL,
            UNIQUE(referido_id, beneficiario_id)
        )
    """)

    cur.execute("CREATE TABLE IF NOT EXISTS sistema (clave TEXT PRIMARY KEY, valor TEXT NOT NULL DEFAULT '')")
    cur.execute("CREATE TABLE IF NOT EXISTS bienvenidas_canales (telegram_id INTEGER PRIMARY KEY, fecha TEXT NOT NULL)")
    cur.execute("CREATE TABLE IF NOT EXISTS pagos_diarios (fecha TEXT PRIMARY KEY, fecha_proceso TEXT NOT NULL, total REAL NOT NULL DEFAULT 0, inversiones INTEGER NOT NULL DEFAULT 0)")
    # Saldo diario declarado por el administrador para la billetera externa.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS fondos_diarios (
            fecha TEXT PRIMARY KEY, monto REAL NOT NULL CHECK(monto >= 0),
            registrado_por INTEGER NOT NULL, fecha_registro TEXT NOT NULL
        )
    """)
    # Saldo neto calculado para operar al día siguiente.
    try:
        cur.execute("ALTER TABLE fondos_diarios ADD COLUMN saldo_cierre REAL")
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("ALTER TABLE pagos_diarios ADD COLUMN cuota REAL NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("ALTER TABLE usuarios ADD COLUMN ganancias_disponibles REAL NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("ALTER TABLE usuarios ADD COLUMN last_activity TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    for column_sql in [
        "ALTER TABLE usuarios ADD COLUMN email TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE usuarios ADD COLUMN telefono TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE usuarios ADD COLUMN pais TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE usuarios ADD COLUMN wallet_retiro TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE usuarios ADD COLUMN registro_completo INTEGER NOT NULL DEFAULT 0",
    ]:
        try:
            cur.execute(column_sql)
        except sqlite3.OperationalError:
            pass
    try:
        cur.execute("ALTER TABLE depositos ADD COLUMN plan_monto REAL NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("ALTER TABLE depositos ADD COLUMN inversion_id INTEGER")
    except sqlite3.OperationalError:
        pass
    # Los depósitos aprobados antiguos que aún no están vinculados a una inversión
    # se consideran planes disponibles por el mismo importe del depósito.
    cur.execute("""
        UPDATE depositos
        SET plan_monto = monto
        WHERE estado = 'aprobado'
          AND COALESCE(plan_monto, 0) <= 0
          AND inversion_id IS NULL
    """)
    cur.execute("INSERT OR IGNORE INTO sistema(clave, valor) VALUES ('mantenimiento','0')")
    cur.execute("INSERT OR IGNORE INTO sistema(clave, valor) VALUES ('cuota_diaria_actual','')")
    cur.execute("INSERT OR IGNORE INTO sistema(clave, valor) VALUES ('acreditacion_fin_de_semana','0')")
    conn.commit()
    conn.close()


# =========================================================
# UTILIDADES
# =========================================================

def format_date_time(value):
    """Separa fecha y hora de valores ISO y las presenta en zona local."""
    raw = str(value or "").strip()
    if not raw:
        return "-", "-"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(ZoneInfo(PROFIT_TIMEZONE))
        return dt.strftime("%d-%m-%y"), dt.strftime("%H:%M:%S")
    except Exception:
        date_part = raw[:10]
        time_part = raw[11:19] if len(raw) >= 19 else "-"
        try:
            date_part = datetime.strptime(date_part, "%Y-%m-%d").strftime("%d-%m-%y")
        except Exception:
            pass
        return date_part or "-", time_part or "-"


def money(value):
    return f"{float(value):,.2f}"


def tx_explorer_url(tx_hash):
    return TRONSCAN_TX_URL + quote(str(tx_hash).strip(), safe="")


def admin_wallet_url():
    # Solo abre la wallet configurada por el administrador.
    # No se usa TRONSCAN como sustituto.
    return ADMIN_WALLET_URL


def is_admin(user_id):
    return ADMIN_TELEGRAM_ID != 0 and user_id == ADMIN_TELEGRAM_ID


def private_only(update):
    chat = update.effective_chat
    return chat is not None and chat.type == ChatType.PRIVATE


def generate_ref_code(telegram_id):
    return f"ref{telegram_id}"


def get_bot_username(context):
    return context.application.bot_data.get("bot_username", "")


def get_user(telegram_id):
    conn = db()
    row = conn.execute(
        "SELECT * FROM usuarios WHERE telegram_id = ?",
        (telegram_id,)
    ).fetchone()
    conn.close()
    return row


def ensure_user(user, start_ref=None):
    conn = db()
    existing = conn.execute(
        "SELECT * FROM usuarios WHERE telegram_id = ?",
        (user.id,)
    ).fetchone()

    if existing:
        conn.execute("""
            UPDATE usuarios
            SET username = ?
            WHERE telegram_id = ?
        """, (
            user.username or "",
            user.id
        ))
        conn.commit()
        conn.close()
        return False

    referido_por = None
    if start_ref:
        candidate = start_ref.strip()
        referrer = conn.execute(
            "SELECT telegram_id FROM usuarios WHERE codigo_referido = ?",
            (candidate,)
        ).fetchone()

        if referrer and int(referrer["telegram_id"]) != user.id:
            referido_por = candidate

    ref_code = generate_ref_code(user.id)

    conn.execute("""
        INSERT INTO usuarios (
            telegram_id, nombre, username, codigo_referido,
            referido_por, fecha_registro, registro_completo
        )
        VALUES (?, ?, ?, ?, ?, ?, 0)
    """, (
        user.id,
        "",
        user.username or "",
        ref_code,
        referido_por,
        now_iso()
    ))

    if referido_por:
        referrer = conn.execute(
            "SELECT telegram_id FROM usuarios WHERE codigo_referido = ?",
            (referido_por,)
        ).fetchone()

        if referrer:
            conn.execute("""
                INSERT OR IGNORE INTO referidos (
                    referido_id, referidor_id, nivel, bono, fecha
                )
                VALUES (?, ?, 1, 0, ?)
            """, (
                user.id,
                referrer["telegram_id"],
                now_iso()
            ))

    conn.commit()
    conn.close()
    return True


def add_movement(telegram_id, tipo, amount, description):
    conn = db()
    conn.execute("""
        INSERT INTO movimientos (
            telegram_id, tipo, monto, descripcion, fecha
        )
        VALUES (?, ?, ?, ?, ?)
    """, (
        telegram_id, tipo, amount, description, now_iso()
    ))
    conn.commit()
    conn.close()


def withdrawal_wait_info(telegram_id):
    """Devuelve (puede_retirar, segundos_restantes) usando retiros pendientes/aprobados."""
    conn = db()
    row = conn.execute("""
        SELECT fecha
        FROM retiros
        WHERE telegram_id = ?
          AND estado IN ('pendiente', 'aprobado')
        ORDER BY id DESC
        LIMIT 1
    """, (telegram_id,)).fetchone()
    conn.close()
    if not row or not row["fecha"]:
        return True, 0
    try:
        last = datetime.fromisoformat(row["fecha"])
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
    except Exception:
        return True, 0
    elapsed = (datetime.now(timezone.utc) - last).total_seconds()
    remaining = max(0, WITHDRAWAL_INTERVAL_DAYS * 86400 - elapsed)
    return remaining <= 0, int(remaining)


def withdrawal_wait_text(seconds):
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    minutes = (seconds % 3600) // 60
    if days > 0:
        return f"{days} día(s) y {hours} hora(s)"
    if hours > 0:
        return f"{hours} hora(s) y {minutes} minuto(s)"
    return f"{minutes} minuto(s)"


def user_balance(telegram_id):
    row = get_user(telegram_id)
    if not row:
        return 0.0
    return float(row["saldo"])


def registration_complete(telegram_id):
    row = get_user(telegram_id)
    if not row:
        return False
    return bool(int(row["registro_completo"] or 0)) and bool((row["username"] or "").strip())


def registration_missing_step(row, telegram_user=None):
    username = (telegram_user.username if telegram_user else row["username"]) or ""
    if not username.strip():
        return "username"
    if not (row["nombre"] or "").strip():
        return "nombre"
    if not (row["email"] or "").strip():
        return "email"
    if not (row["telefono"] or "").strip():
        return "telefono"
    if not (row["pais"] or "").strip():
        return "pais"
    if not (row["wallet_retiro"] or "").strip():
        return "wallet"
    return None


def save_registration_field(telegram_id, field, value):
    allowed = {"nombre", "email", "telefono", "pais", "wallet_retiro"}
    if field not in allowed:
        raise ValueError("Campo de registro no permitido")
    conn = db()
    conn.execute(f"UPDATE usuarios SET {field}=? WHERE telegram_id=?", (value.strip(), telegram_id))
    conn.commit(); conn.close()


def mark_registration_complete_if_ready(telegram_id, telegram_user=None):
    conn = db()
    row = conn.execute("SELECT * FROM usuarios WHERE telegram_id=?", (telegram_id,)).fetchone()
    if not row:
        conn.close(); return False
    username = (telegram_user.username if telegram_user else row["username"]) or ""
    complete = bool(username.strip() and row["nombre"].strip() and row["email"].strip() and row["telefono"].strip() and row["pais"].strip() and row["wallet_retiro"].strip())
    conn.execute("UPDATE usuarios SET username=?, registro_completo=? WHERE telegram_id=?", (username.strip(), 1 if complete else 0, telegram_id))
    conn.commit(); conn.close()
    return complete


async def prompt_registration(update, context, force_step=None, user=None):
    user = user or getattr(update, "effective_user", None)
    if user is None:
        raise ValueError("No se pudo identificar al usuario para el registro")
    row = get_user(user.id)
    if not row:
        ensure_user(user)
        row = get_user(user.id)
    step = force_step or registration_missing_step(row, user)
    context.user_data["registration_step"] = step
    messages = {
        "username": (
            "📝 *REGISTRO OBLIGATORIO*\n\n"
            "Antes de utilizar el sistema debes configurar un *nombre de usuario de Telegram (@usuario)*.\n\n"
            "Ve a *Ajustes de Telegram → Editar perfil → Nombre de usuario*, configura uno y después vuelve al bot y pulsa /start."
        ),
        "nombre": "👤 *REGISTRO — NOMBRE*\n\nEscribe tu nombre y apellidos.",
        "email": "📧 *REGISTRO — CORREO*\n\nEscribe tu dirección de correo electrónico.",
        "telefono": "📱 *REGISTRO — TELÉFONO*\n\nEscribe tu número de teléfono con el que podamos contactarte por WhatsApp.",
        "pais": "🌎 *REGISTRO — PAÍS*\n\nEscribe el país donde resides.",
        "wallet": "💳 *REGISTRO — WALLET DE RETIRO*\n\nEscribe tu dirección de *USDT TRC20* donde deseas recibir tus retiros.",
    }
    message = getattr(update, "effective_message", None) or update
    await message.reply_text(messages[step], parse_mode="Markdown")


async def registration_text(update, context, text):
    user = update.effective_user
    row = get_user(user.id)
    if not row:
        ensure_user(user)
        row = get_user(user.id)
    # Telegram username debe existir; el bot no puede crearlo por el usuario.
    if not (user.username or "").strip():
        await prompt_registration(update, context, "username")
        return True
    conn = db(); conn.execute("UPDATE usuarios SET username=? WHERE telegram_id=?", (user.username.strip(), user.id)); conn.commit(); conn.close()
    row = get_user(user.id)
    step = context.user_data.get("registration_step") or registration_missing_step(row, user)
    if not step:
        mark_registration_complete_if_ready(user.id, user)
        context.user_data.pop("registration_step", None)
        return False
    if step == "username":
        await prompt_registration(update, context, "nombre")
        return True
    if step == "nombre":
        if len(text) < 2:
            await update.message.reply_text("⚠️ Escribe tu nombre y apellidos.")
            return True
        save_registration_field(user.id, "nombre", text)
        await prompt_registration(update, context, "email")
        return True
    if step == "email":
        import re
        if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", text):
            await update.message.reply_text("⚠️ Ese correo no parece válido. Escríbelo nuevamente.")
            return True
        save_registration_field(user.id, "email", text)
        await prompt_registration(update, context, "telefono")
        return True
    if step == "telefono":
        digits = "".join(ch for ch in text if ch.isdigit())
        if len(digits) < 7:
            await update.message.reply_text("⚠️ Introduce un número de teléfono válido para WhatsApp.")
            return True
        save_registration_field(user.id, "telefono", text)
        await prompt_registration(update, context, "pais")
        return True
    if step == "pais":
        if len(text) < 2:
            await update.message.reply_text("⚠️ Escribe el nombre de tu país.")
            return True
        save_registration_field(user.id, "pais", text)
        await prompt_registration(update, context, "wallet")
        return True
    if step == "wallet":
        address = text.strip()
        if len(address) < 20 or not address.startswith("T"):
            await update.message.reply_text("⚠️ Introduce una dirección USDT TRC20 válida. Normalmente comienza por T.")
            return True
        save_registration_field(user.id, "wallet_retiro", address)
        complete = mark_registration_complete_if_ready(user.id, user)
        context.user_data.pop("registration_step", None)
        if complete:
            await update.message.reply_text("✅ *REGISTRO COMPLETADO*\n\nAhora debes unirte a los dos canales oficiales para habilitar el panel.", parse_mode="Markdown")
            try:
                registered = get_user(user.id)
                await context.bot.send_message(
                    chat_id=ADMIN_TELEGRAM_ID,
                    text=(
                        "🆕 *NUEVO USUARIO REGISTRADO*\n\n"
                        f"👤 Nombre: {registered['nombre'] or '-'}\n"
                        f"👤 User: @{registered['username'] or '-'}\n"
                        f"🆔 ID Telegram: `{registered['telegram_id']}`\n"
                        f"📧 Correo: {registered['email'] or '-'}\n"
                        f"📱 WhatsApp: {registered['telefono'] or '-'}\n"
                        f"🌎 País: {registered['pais'] or '-'}\n"
                        f"💳 Wallet USDT TRC20: `{registered['wallet_retiro'] or '-'}`\n"
                        f"📅 Registro: {registered['fecha_registro'] or '-'}"
                    ),
                    parse_mode="Markdown"
                )
            except Exception as e:
                print(f"⚠️ No se pudo notificar el nuevo registro al admin: {e}")
            await send_channel_join_gate(user.id, context, user.id)
        return True
    return False


# =========================================================
# MANTENIMIENTO Y ESTADO DEL SISTEMA
# =========================================================
def is_maintenance():
    try:
        conn = db(); row = conn.execute("SELECT valor FROM sistema WHERE clave='mantenimiento'").fetchone(); conn.close()
        return bool(row and row["valor"] == "1")
    except Exception:
        return False

def set_maintenance(enabled):
    conn = db(); conn.execute("INSERT OR REPLACE INTO sistema(clave,valor) VALUES('mantenimiento',?)", ("1" if enabled else "0",)); conn.commit(); conn.close()


def get_system_value(key, default=""):
    conn = db()
    row = conn.execute("SELECT valor FROM sistema WHERE clave=?", (key,)).fetchone()
    conn.close()
    return row["valor"] if row else default


def set_system_value(key, value):
    conn = db()
    conn.execute("INSERT OR REPLACE INTO sistema(clave,valor) VALUES(?,?)", (key, str(value)))
    conn.commit(); conn.close()

async def broadcast_users(bot, text):
    conn = db(); rows = conn.execute("SELECT telegram_id FROM usuarios ORDER BY id ASC").fetchall(); conn.close()
    sent = failed = 0
    for row in rows:
        try:
            await bot.send_message(chat_id=row["telegram_id"], text=text)
            sent += 1
        except Exception as e:
            failed += 1
            print(f"⚠️ Broadcast fallo {row['telegram_id']}: {e}")
    return sent, failed

async def send_image_to_user(bot, chat_id, image_path, caption=None):
    if not image_path.exists():
        print(f"⚠️ Imagen no encontrada: {image_path}")
        return False
    try:
        with open(image_path, "rb") as photo:
            await bot.send_photo(chat_id=chat_id, photo=photo, caption=caption or None, parse_mode="Markdown" if caption else None)
        return True
    except Exception as e:
        print(f"⚠️ Error enviando imagen a {chat_id}: {e}")
        return False


async def broadcast_image(bot, image_path, caption=None):
    conn = db(); rows = conn.execute("SELECT telegram_id FROM usuarios ORDER BY id ASC").fetchall(); conn.close()
    sent = failed = 0
    for row in rows:
        if await send_image_to_user(bot, row["telegram_id"], image_path, caption):
            sent += 1
        else:
            failed += 1
    return sent, failed


async def maintenance_guard(update):
    if is_admin(update.effective_user.id):
        return False
    if is_maintenance():
        if update.message:
            await send_image_to_user(update.get_bot(), update.effective_user.id, LOCK_IMAGE)
        elif update.callback_query:
            await update.callback_query.answer("🔧 Bot en mantenimiento. Intenta más tarde.", show_alert=True)
        return True
    return False

# =========================================================
# SUSCRIPCIÓN OBLIGATORIA A LOS CANALES PÚBLICOS
# =========================================================

INVESTMENT_CHANNEL_URL = "https://t.me/inversiones_invest_trading"
WITHDRAWAL_CHANNEL_URL = "https://t.me/retiros_invest_trading"


async def channel_membership_status(bot, user_id, channel_id):
    """Devuelve True si el usuario pertenece al canal; falla cerrado si no se puede verificar."""
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        status = str(getattr(member, "status", ""))
        if status in ("creator", "administrator", "member"):
            return True
        if status == "restricted":
            return bool(getattr(member, "is_member", False))
        return False
    except Exception as exc:
        print(f"No se pudo verificar membresía: canal={channel_id}, usuario={user_id}, error={type(exc).__name__}: {exc}")
        return False


async def user_joined_required_channels(bot, user_id):
    investment_ok = await channel_membership_status(bot, user_id, INVESTMENT_CHANNEL_ID)
    withdrawal_ok = await channel_membership_status(bot, user_id, WITHDRAWAL_CHANNEL_ID)
    return investment_ok and withdrawal_ok, investment_ok, withdrawal_ok


async def send_channel_join_gate(chat_id, context, user_id, edit_message=None):
    """Muestra los dos canales y bloquea el acceso al panel hasta verificar la membresía."""
    _, investment_ok, withdrawal_ok = await user_joined_required_channels(context.bot, user_id)
    status_lines = [
        f"{'✅' if investment_ok else '❌'} Canal de inversiones",
        f"{'✅' if withdrawal_ok else '❌'} Canal de retiros",
    ]
    text = (
        "🔐 *SUSCRIPCIÓN OBLIGATORIA*\n\n"
        "Tu registro está completo. Para acceder al panel, debes unirte a los dos canales oficiales.\n\n"
        + "\n".join(status_lines)
        + "\n\nDespués de unirte a ambos, pulsa *Ya me uní, verificar*."
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("📈 Unirme al canal de inversiones", url=INVESTMENT_CHANNEL_URL)],
        [InlineKeyboardButton("💸 Unirme al canal de retiros", url=WITHDRAWAL_CHANNEL_URL)],
        [InlineKeyboardButton("🔄 Ya me uní, verificar", callback_data="verify_channels")],
    ])
    if edit_message is not None:
        try:
            await edit_message.edit_message_text(text, parse_mode="Markdown", reply_markup=markup)
            return
        except Exception:
            pass
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)


async def publish_registration_welcome_once(bot, user):
    """Publica bienvenida en el canal de inversiones una sola vez tras verificar ambos canales."""
    conn = db()
    existing = conn.execute("SELECT telegram_id FROM bienvenidas_canales WHERE telegram_id=?", (user.id,)).fetchone()
    if existing:
        conn.close()
        return
    conn.execute("INSERT OR IGNORE INTO bienvenidas_canales(telegram_id, fecha) VALUES(?, ?)", (user.id, now_iso()))
    conn.commit()
    conn.close()
    username = (getattr(user, "username", "") or "").strip()
    public_user = f"@{username}" if username else "Un nuevo miembro"
    try:
        await bot.send_message(
            chat_id=INVESTMENT_CHANNEL_ID,
            text=(
                "🎉 ¡NUEVO USUARIO BIENVENIDO!\n\n"
                f"👤 {public_user} se ha registrado en Invest Trading y ya pertenece a nuestros dos canales oficiales.\n"
                "🤝 ¡Le damos la bienvenida a nuestra comunidad de inversión!"
            ),
        )
    except Exception as exc:
        conn = db()
        conn.execute("DELETE FROM bienvenidas_canales WHERE telegram_id=?", (user.id,))
        conn.commit()
        conn.close()
        print(f"No se pudo publicar bienvenida en canal de inversiones: {type(exc).__name__}: {exc}")


async def verify_channels_callback(query, context):
    user = query.from_user
    if is_admin(user.id):
        await query.edit_message_text("👑 El administrador no necesita verificar la suscripción de usuario.")
        return
    if not registration_complete(user.id):
        await query.answer("Primero debes completar el registro.", show_alert=True)
        return
    all_joined, investment_ok, withdrawal_ok = await user_joined_required_channels(context.bot, user.id)
    if not all_joined:
        missing = []
        if not investment_ok:
            missing.append("canal de inversiones")
        if not withdrawal_ok:
            missing.append("canal de retiros")
        await send_channel_join_gate(user.id, context, user.id, edit_message=query)
        return
    await publish_registration_welcome_once(context.bot, user)
    await query.edit_message_text(
        "✅ *SUSCRIPCIÓN VERIFICADA*\n\nYa perteneces a los dos canales oficiales. Tu acceso al panel está habilitado.",
        parse_mode="Markdown",
    )
    await send_user_menu(user.id, context, "👋 *Bienvenido a Invest Trading*\n\nTu registro y suscripción están verificados. Selecciona una opción:")


# =========================================================
# MENÚS
# =========================================================

def user_keyboard():
    # Teclado organizado en dos columnas para mantener el panel compacto y uniforme.
    return ReplyKeyboardMarkup([
        ["👤 Mi cuenta", "💰 Planes de Inversión"],
        ["🚀 Invertir Plan", "🔄 Reinvertir saldo"],
        ["💸 Retirar", "🤝 Referidos"],
        ["📜 Historial", "📅 Cuotas Mensuales"],
        ["📘 Guia de Usuario del bot de Inversion", "🆘 Soporte"],
        ["ℹ️ Información"],
    ], resize_keyboard=True, is_persistent=True)


def admin_keyboard():
    conn = db()
    deposited = conn.execute("SELECT COALESCE(SUM(total_depositado),0) s FROM usuarios").fetchone()["s"]
    invested = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]
    conn.close()
    return ReplyKeyboardMarkup([
        # Fila informativa independiente: no ejecuta ninguna acción al pulsarla.
        [f"📥 Depositado: {money(deposited)} USDT\n📈 Invertido: {money(invested)} USDT"],
        ["👥 Usuarios", "📥 Depósitos"],
        ["📤 Retiros", "📈 Inversiones"],
        ["💾 Crear respaldo", "♻️ Restaurar respaldo"],
        ["🔒 Bloquear bot", "🔓 Desbloquear bot"],
        ["📊 Cuotas Diarias", "📅 Cuotas Mensuales"],
        ["📊 Sostenibilidad\nEconómica", "📜 Historial General"],
        ["📊 Estado", "📢 Enviar mensaje"],
    ], resize_keyboard=True, is_persistent=True)

def back_inline(callback="admin_home"):
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Panel", callback_data=callback)]])


async def send_user_menu(chat_id, context, text=None):
    if text is None:
        text = "🏦 *MENÚ PRINCIPAL*\n\nSelecciona una opción:"
    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=user_keyboard(),
        parse_mode="Markdown"
    )


async def send_user_guide(chat_id, context, registration_button=False):
    """Envía la guía PDF oficial al usuario con navegación opcional al registro."""
    if not USER_GUIDE_PDF.exists():
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ La Guia de Usuario del bot de Inversion no está disponible en este momento."
        )
        return

    if registration_button:
        caption = (
            "📘 *GUÍA DE USUARIO*\n\n"
            "Este PDF explica el funcionamiento del sistema, los planes de inversión, "
            "depósitos, ganancias, referidos, retiros e historial.\n\n"
            "📚 Te recomendamos estudiarlo antes de registrarte.\n\n"
            "Cuando estés listo, pulsa *📝 REGISTRO* para comenzar el registro."
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("📝 REGISTRO", callback_data="start_registration")],
            [InlineKeyboardButton("📘 Guia de Usuario del bot de Inversion", callback_data="user_guide")]
        ])
    else:
        caption = (
            "📘 *GUÍA DE USUARIO*\n\n"
            "Aquí tienes la guía para consultar y descargar cuando quieras."
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
        ])

    with open(USER_GUIDE_PDF, "rb") as document:
        await context.bot.send_document(
            chat_id=chat_id,
            document=document,
            caption=caption,
            parse_mode="Markdown",
            reply_markup=markup
        )


async def send_admin_menu(chat_id, context, text=None):
    conn = db()
    registered = conn.execute("SELECT COUNT(*) c FROM usuarios").fetchone()["c"]
    active_recent = conn.execute("SELECT COUNT(*) c FROM usuarios WHERE last_activity >= ?", ((datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat(),)).fetchone()["c"]
    conn.close()
    if text is None:
        text = "👑 *PANEL DE ADMINISTRACIÓN*"
    text += f"\n\n👥 Usuarios registrados: *{registered}*\n🟢 Activos recientes (últimos 5 min): *{active_recent}*\n_Actividad reciente aproximada; Telegram no ofrece un contador real de usuarios conectados._\n\nSelecciona una opción:"
    await context.bot.send_message(
        chat_id=chat_id, text=text, reply_markup=admin_keyboard(), parse_mode="Markdown"
    )


# =========================================================
# /START
# =========================================================

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private_only(update):
        return

    user = update.effective_user

    if await maintenance_guard(update):
        return

    start_ref = None
    if context.args:
        start_ref = context.args[0]

    is_new = ensure_user(user, start_ref)

    if is_admin(user.id):
        await send_admin_menu(
            user.id,
            context,
            "👑 *PANEL DE ADMINISTRACIÓN*\n\n"
            "Este usuario tiene acceso exclusivamente al panel administrativo."
        )
        return

    # La imagen de bienvenida se envía a todo usuario creado por primera vez
    # mediante /start, incluidos quienes llegan con un enlace de referido.
    if is_new:
        try:
            if WELCOME_IMAGE.is_file():
                with open(WELCOME_IMAGE, "rb") as photo:
                    await context.bot.send_photo(
                        chat_id=user.id,
                        photo=photo,
                        caption=f"👋 ¡Bienvenido/a, {user.first_name or 'usuario'}! Gracias por unirte."
                    )
            else:
                print(f"⚠️ No se encontró la imagen de bienvenida: {WELCOME_IMAGE}")
        except Exception as e:
            print(f"⚠️ No se pudo enviar bienvenida al usuario {user.id}: {type(e).__name__}: {e}")

    row = get_user(user.id)

    # Todo usuario que aún no haya completado el registro recibe primero
    # la Guia de Usuario del bot de Inversion y el botón 📝 REGISTRO. Esto también corrige los
    # casos de usuarios creados previamente pero que quedaron incompletos.
    step = registration_missing_step(row, user) if row else "username"
    if step:
        await send_user_guide(user.id, context, registration_button=True)
        return

    mark_registration_complete_if_ready(user.id, user)
    all_joined, _, _ = await user_joined_required_channels(context.bot, user.id)
    if not all_joined:
        await send_channel_join_gate(user.id, context, user.id)
        return
    await publish_registration_welcome_once(context.bot, user)
    await send_user_menu(
        user.id,
        context,
        f"👋 *Bienvenido, {user.first_name or 'usuario'}*\n\n"
        "Tu registro y suscripción a los canales están verificados. Selecciona una opción:"
    )


# =========================================================
# /ADMIN
# =========================================================

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private_only(update):
        return

    user = update.effective_user

    if not is_admin(user.id):
        await update.message.reply_text("⛔ No autorizado.")
        return

    await send_admin_menu(user.id, context)


# =========================================================
# CUENTA
# =========================================================

async def show_account(query):
    user_id = query.from_user.id
    # Reparación: si por alguna razón el registro no existe, se crea/actualiza aquí.
    row = get_user(user_id)
    if not row:
        ensure_user(query.from_user)
        row = get_user(user_id)

    if not row:
        return await query.edit_message_text(
            "⚠️ No se pudo cargar tu cuenta. Pulsa /start y vuelve a intentarlo.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]])
        )

    conn = db()
    total_depositado_db = conn.execute(
        "SELECT COALESCE(SUM(monto), 0) AS s FROM depositos WHERE telegram_id=? AND estado='aprobado'",
        (user_id,)
    ).fetchone()["s"]
    total_retirado_db = conn.execute(
        "SELECT COALESCE(SUM(monto), 0) AS s FROM retiros WHERE telegram_id=? AND estado='aprobado'",
        (user_id,)
    ).fetchone()["s"]
    ganancias_diarias_db = conn.execute(
        "SELECT COALESCE(SUM(monto),0) AS s FROM movimientos WHERE telegram_id=? AND tipo='ganancia'",
        (user_id,)
    ).fetchone()["s"]
    bonos_directos_db = conn.execute(
        "SELECT COALESCE(SUM(monto),0) AS s FROM movimientos WHERE telegram_id=? AND tipo='bono_referido'",
        (user_id,)
    ).fetchone()["s"]
    bonos_indirectos_db = conn.execute(
        "SELECT COALESCE(SUM(monto),0) AS s FROM movimientos WHERE telegram_id=? AND tipo='bono_referido_multinivel'",
        (user_id,)
    ).fetchone()["s"]
    conn.close()
    total_depositado = max(float(row["total_depositado"] or 0), float(total_depositado_db or 0))
    total_retirado = max(float(row["total_retirado"] or 0), float(total_retirado_db or 0))
    ganancias_diarias = float(ganancias_diarias_db or 0)
    bonos_referidos = float(bonos_directos_db or 0) + float(bonos_indirectos_db or 0)
    texto = (
        "👤 *MI CUENTA*\n\n"
        f"🆔 ID: `{row['telegram_id']}`\n"
        f"👤 User: @{row['username'] or '-'}\n"
        f"👤 Nombre: {row['nombre'] or '-'}\n"
        f"💰 Saldo disponible: *{money(row['saldo'])} USDT*\n"
        f"📥 Total depositado: *{money(total_depositado)} USDT*\n"
        f"📈 Capital invertido: *{money(row['invertido'])} USDT*\n"
        f"💵 Total ganancias diarias: *{money(ganancias_diarias)} USDT*\n"
        f"🎁 Total por bonos referidos: *{money(bonos_referidos)} USDT*\n"
        f"📤 Total retirado: *{money(total_retirado)} USDT*\n\n"
        "El saldo disponible es el dinero acreditado que todavía no está invertido y puede utilizarse según los planes disponibles."
    )

    await query.edit_message_text(
        texto,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💎 Planes de Inversión", callback_data="user_plans")],
            [InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
        ])
    )


# =========================================================
# REINVERSIÓN DE GANANCIAS
# =========================================================

async def show_reinvest(query):
    user_id = query.from_user.id
    row = get_user(user_id)
    gains = float(row["ganancias_disponibles"] or 0) if row else 0.0
    if gains < MIN_INVESTMENT:
        await query.edit_message_text(
            "🔄 *REINVERTIR SALDO*\n\n"
            f"Tu saldo acumulado de ganancias es de *{money(gains)} USDT*.\n\n"
            f"⚠️ No es suficiente para una nueva inversión. El mínimo para reinvertir es de *{money(MIN_INVESTMENT)} USDT*.\n\n"
            "Puedes seguir acumulando ganancias o retirarlas cuando cumplas las condiciones de retiro.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]])
        )
        return
    buttons=[]; row_buttons=[]
    for amount in INVESTMENT_PLANS:
        if amount <= gains:
            row_buttons.append(InlineKeyboardButton(f"🟢 {money(amount)} USDT", callback_data=f"reinvest_{amount}"))
            if len(row_buttons)==3:
                buttons.append(row_buttons); row_buttons=[]
    if row_buttons: buttons.append(row_buttons)
    buttons.append([InlineKeyboardButton("⬅️ Atrás", callback_data="user_home")])
    await query.edit_message_text(
        "🔄 *REINVERTIR SALDO*\n\n"
        f"Ganancias disponibles para reinvertir: *{money(gains)} USDT*\n\n"
        "Selecciona el nuevo plan. El importe se descontará únicamente de tus ganancias disponibles y se creará como una nueva inversión independiente.",
        parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons)
    )


def credit_referral_bonus(conn, referred_user_id, investment_amount, investment_id):
    """Acredita bono únicamente por las dos primeras inversiones del referido.
    Plan 1 = 3%; Plan 2 = 1,5%; desde Plan 3 no hay más bono.
    El orden se determina por el ID de activación de la inversión.
    """
    row = conn.execute("SELECT referido_por FROM usuarios WHERE telegram_id=?", (referred_user_id,)).fetchone()
    if not row or not row["referido_por"]:
        return 0.0, None, 0
    referrer = conn.execute("SELECT telegram_id FROM usuarios WHERE codigo_referido=?", (row["referido_por"],)).fetchone()
    if not referrer or int(referrer["telegram_id"]) == int(referred_user_id):
        return 0.0, None, 0

    activation_number = conn.execute(
        "SELECT COUNT(*) AS c FROM inversiones WHERE telegram_id=? AND id<=?",
        (referred_user_id, investment_id)
    ).fetchone()["c"]
    if activation_number == 1:
        rate = REFERRAL_BONUS_FIRST_RATE
    elif activation_number == 2:
        rate = REFERRAL_BONUS_SECOND_RATE
    else:
        return 0.0, None, activation_number

    bonus = round(float(investment_amount) * rate, 2)
    if bonus <= 0:
        return 0.0, None, activation_number
    conn.execute("UPDATE usuarios SET saldo=saldo+?, ganancias_disponibles=ganancias_disponibles+?, ganancias=ganancias+? WHERE telegram_id=?", (bonus, bonus, bonus, referrer["telegram_id"]))
    conn.execute("UPDATE referidos SET bono=bono+? WHERE referido_id=? AND referidor_id=?", (bonus, referred_user_id, referrer["telegram_id"]))
    conn.execute("INSERT INTO movimientos(telegram_id,tipo,monto,descripcion,fecha) VALUES(?,?,?,?,?)", (referrer["telegram_id"], "bono_referido", bonus, f"Bono de referido Plan {activation_number} ({rate*100:.2f}%) por inversión #{investment_id}", now_iso()))
    return bonus, int(referrer["telegram_id"]), activation_number


def credit_multilevel_referral_bonuses(conn, referred_user_id, investment_amount, investment_id):
    """Acredita 0,1% del primer plan a cada antepasado situado a 4-14 enlaces.
    Así, el nivel 1 recibe por descendientes de niveles 5-15, el nivel 2 por 6-16, etc.
    Solo se paga una vez por pareja referido/beneficiario.
    """
    activation_number = conn.execute(
        "SELECT COUNT(*) AS c FROM inversiones WHERE telegram_id=? AND id<=?",
        (referred_user_id, investment_id)
    ).fetchone()["c"]
    if activation_number != 1:
        return []

    row = conn.execute(
        "SELECT referido_por FROM usuarios WHERE telegram_id=?",
        (referred_user_id,)
    ).fetchone()
    if not row or not row["referido_por"]:
        return []

    bonuses = []
    current_code = row["referido_por"]
    seen = {int(referred_user_id)}
    distance = 1
    while current_code and distance <= 14:
        ancestor = conn.execute(
            "SELECT telegram_id, referido_por FROM usuarios WHERE codigo_referido=?",
            (current_code,)
        ).fetchone()
        if not ancestor:
            break
        beneficiary_id = int(ancestor["telegram_id"])
        if beneficiary_id in seen:
            break
        seen.add(beneficiary_id)

        # El usuario que invita es nivel 1; su referido directo es nivel 2.
        # Por eso los niveles 5-15 están a 4-14 enlaces del beneficiario.
        if 4 <= distance <= 14:
            bonus = round(float(investment_amount) * REFERRAL_MULTILEVEL_BONUS_RATE, 2)
            if bonus > 0:
                cur = conn.execute("""
                    INSERT OR IGNORE INTO bonos_multinivel
                    (referido_id, beneficiario_id, inversion_id, monto, fecha)
                    VALUES (?, ?, ?, ?, ?)
                """, (referred_user_id, beneficiary_id, investment_id, bonus, now_iso()))
                if cur.rowcount == 1:
                    conn.execute("""
                        UPDATE usuarios
                        SET saldo=saldo+?, ganancias_disponibles=ganancias_disponibles+?,
                            ganancias=ganancias+?
                        WHERE telegram_id=?
                    """, (bonus, bonus, bonus, beneficiary_id))
                    conn.execute("""
                        INSERT INTO movimientos
                        (telegram_id, tipo, monto, descripcion, fecha)
                        VALUES (?, 'bono_referido_multinivel', ?, ?, ?)
                    """, (
                        beneficiary_id, bonus,
                        f"Bono multinivel 0,1% por primer plan del referido {referred_user_id}, inversión #{investment_id}, distancia {distance}",
                        now_iso()
                    ))
                    bonuses.append((beneficiary_id, bonus, distance))
        current_code = ancestor["referido_por"]
        distance += 1

    return bonuses


async def perform_reinvestment(query, amount):
    user_id = query.from_user.id
    if amount not in INVESTMENT_PLANS or amount < MIN_INVESTMENT:
        await query.answer("Plan no disponible.", show_alert=True); return
    conn=db()
    row=conn.execute("SELECT ganancias_disponibles FROM usuarios WHERE telegram_id=?",(user_id,)).fetchone()
    gains=float(row["ganancias_disponibles"] or 0) if row else 0.0
    if gains < amount:
        conn.close()
        await query.answer(f"No tienes {money(amount)} USDT de ganancias disponibles para este plan.", show_alert=True); return
    now=now_iso()
    cur=conn.execute("INSERT INTO inversiones(telegram_id,plan,capital,ganancia_acumulada,tasa_diaria,multiplicador_objetivo,estado,fecha_inicio,ultimo_calculo) VALUES(?,?,?,0,0,2.0,'activa',?,?)",(user_id,f"Plan {money(amount)} USDT",amount,now,now))
    investment_id=cur.lastrowid
    conn.execute("UPDATE usuarios SET saldo=saldo-?, ganancias_disponibles=ganancias_disponibles-? WHERE telegram_id=?",(amount,amount,user_id))
    bonus, referrer_id, referral_plan_number=credit_referral_bonus(conn,user_id,amount,investment_id)
    multilevel_bonuses = credit_multilevel_referral_bonuses(conn, user_id, amount, investment_id)
    conn.commit(); conn.close()
    add_movement(user_id,"reinversion",amount,f"Reinversión de ganancias: Plan {money(amount)} USDT")
    if bonus and referrer_id:
        try:
            await query.get_bot().send_message(chat_id=referrer_id,text=("🎁 *BONO DE REFERIDO ACREDITADO*\n\n" f"Has recibido *{money(bonus)} USDT* por el *Plan {referral_plan_number}* de *{money(amount)} USDT* realizado por un usuario que se registró con tu enlace."),parse_mode="Markdown")
        except Exception as e: print(f"Error notificando bono: {e}")
    for beneficiary_id, multilevel_bonus, distance in multilevel_bonuses:
        try:
            await query.get_bot().send_message(
                chat_id=beneficiary_id,
                text=("🎁 *BONO MULTINIVEL ACREDITADO*\\n\\n"
                      f"Has recibido *{money(multilevel_bonus)} USDT* (0,1%) por el primer plan de inversión de un usuario de tu red, situado a {distance} niveles de distancia."),
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"Error notificando bono multinivel: {e}")
    await query.edit_message_text(
        "✅ *REINVERSIÓN CREADA*\n\n"
        f"Plan: *{money(amount)} USDT*\n"
        f"Ganancias utilizadas: *{money(amount)} USDT*\n\n"
        "La inversión ya quedó activa y es independiente de tus demás planes.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📈 Ver inversiones", callback_data="user_invest")],
            [InlineKeyboardButton("📜 Ver historial de inversiones", callback_data="user_history_investments")],
            [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
        ])
    )


# =========================================================
# REFERIDOS
# =========================================================

async def show_referrals(query, context):
    user_id = query.from_user.id
    row = get_user(user_id)

    if not row:
        return

    username = get_bot_username(context)
    ref_code = row["codigo_referido"] or generate_ref_code(user_id)

    link = f"https://t.me/{username}?start={ref_code}" if username else (
        f"Abre el bot y usa tu código: {ref_code}"
    )

    conn = db()
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM referidos WHERE referidor_id = ?",
        (user_id,)
    ).fetchone()["c"]

    bonus = conn.execute(
        "SELECT COALESCE(SUM(monto), 0) AS total "
        "FROM movimientos WHERE telegram_id = ? "
        "AND tipo IN ('bono_referido', 'bono_referido_multinivel')",
        (user_id,)
    ).fetchone()["total"]
    conn.close()

    share_text = (
        "Únete a este bot para conocer el sistema de inversión:\n\n"
        f"{link}"
    )

    share_url = (
        "https://t.me/share/url?"
        f"url={link.replace(' ', '%20')}"
        f"&text={share_text.replace(' ', '%20')}"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Compartir mi enlace", url=share_url)],
        [InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")],
    ])

    texto = (
        "🤝 *PROGRAMA DE REFERIDOS*\n\n"
        "Tu enlace personal:\n"
        f"`{link}`\n\n"
        f"👥 Personas registradas: *{count}*\n"
        f"🎁 Bonos acumulados: *{money(bonus)} USDT*\n"
        f"📈 Bonificación directa: *Plan 1 = {REFERRAL_BONUS_FIRST_RATE*100:.2f}%* y *Plan 2 = {REFERRAL_BONUS_SECOND_RATE*100:.2f}%*.\n"
        "🎁 Bonificación multinivel adicional: *0,1% del primer plan invertido* de los usuarios situados entre los niveles 5 y 15 de tu red.\n\n"
        "La bonificación se acredita cuando el plan se invierte, no cuando solamente se deposita.\n\n"
        "Comparte el enlace para que otros puedan registrarse usando tu referencia."
    )

    await query.edit_message_text(
        texto,
        parse_mode="Markdown",
        reply_markup=keyboard
    )


# =========================================================
# SOPORTE
# =========================================================

async def show_support(query, context):
    context.user_data["support_waiting"] = True
    await query.edit_message_text(
        "🆘 *SOPORTE*\n\n"
        "Escribe ahora tu consulta o el problema que deseas enviar al administrador.\n\n"
        "Tu mensaje será enviado de forma privada al administrador y su respuesta llegará únicamente a ti.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="user_home")]])
    )


# =========================================================
# INFORMACIÓN
# =========================================================

async def show_info(query):
    temas = [
        "🔹 *¿QUÉ ES EL SISTEMA?*\nEs un sistema de inversión en el que se gestiona el capital mediante operaciones de trading.",
        "🔹 *CUOTAS DIARIAS*\nLas cuotas son variables y dependen de los resultados diarios obtenidos en el mercado.",
        f"🔹 *PLANES DE INVERSIÓN*\nLa inversión mínima es de *{money(MIN_INVESTMENT)} USDT* por plan, mediante la red *TRC20*.",
        "🔹 *FINALIZACIÓN DEL PLAN*\nCada plan termina cuando la ganancia acumulada alcanza el 100% del capital inicial, es decir, cuando el valor total del plan llega al 200% de la inversión inicial.",
        "🔹 *ACREDITACIÓN DE GANANCIAS*\nLa acreditación ordinaria se realiza de lunes a viernes durante el día y puede efectuarse hasta las 18:00. De forma excepcional, el administrador puede habilitar la acreditación de sábado y domingo mediante un comando privado.",
        f"🔹 *RETIROS*\nEl retiro mínimo es de *{money(MIN_WITHDRAWAL)} USDT* y se permite *una solicitud cada 7 días*. Se aplica una comisión del *3%* por cada retiro realizado.",
        "🔹 *REINVERSIÓN*\nPuedes reinvertir el saldo acumulado de tus ganancias como un nuevo plan cuando alcances el mínimo de *50 USDT*.",
        "🔹 *TRANSFERENCIAS INTERNAS*\nNo existe transferencia de saldo entre usuarios dentro del sistema.",
        "🔹 *DEPÓSITOS Y RED*\nLos depósitos se realizan en USDT mediante la red TRC20 y son revisados manualmente por el administrador.",
        f"🔹 *REFERIDOS*\nEl primer plan que active un referido directo genera una bonificación del *{REFERRAL_BONUS_FIRST_RATE*100:.2f}%* y el segundo plan genera *{REFERRAL_BONUS_SECOND_RATE*100:.2f}%*. Además, puedes recibir un bono multinivel del *0,1% del primer plan invertido* por usuarios situados entre los niveles 5 y 15 de tu red.",
    ]
    texto = "ℹ️ *INFORMACIÓN DEL SISTEMA*\n\n" + "\n\n".join(temas)
    await query.edit_message_text(texto, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
    ]))


# =========================================================
# PLANES DE INVERSIÓN
# =========================================================

async def show_plans(query):
    user_id = query.from_user.id
    row = get_user(user_id)
    if not row:
        ensure_user(query.from_user)
        row = get_user(user_id)
    balance = float(row["saldo"]) if row else 0.0

    buttons = []
    # Telegram no permite colocar una imagen dentro de un botón inline.
    # Usamos un icono visual junto al importe; la imagen USDT TRC20 completa
    # se muestra encima del listado de planes.
    row_buttons = []
    for amount in INVESTMENT_PLANS:
        row_buttons.append(InlineKeyboardButton(f"💰 {money(amount)} USDT", callback_data=f"plan_{amount}"))
        if len(row_buttons) == 4:
            buttons.append(row_buttons)
            row_buttons = []
    if row_buttons:
        buttons.append(row_buttons)

    buttons.append([
        InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"),
        InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")
    ])

    texto = (
        "💰 *PLANES DE INVERSIÓN*\n\n"
        f"Saldo disponible: *{money(balance)} USDT*\n"
        "Rendimiento diario: *variable* según la cuota seleccionada por el administrador.\n\n"
        "Selecciona el plan que deseas contratar. Cada vez que eliges un plan se crea una inversión independiente; tus planes anteriores no se reutilizan ni bloquean la compra de otro plan."
    )

    # Mostramos el icono circular enviado por el administrador al entrar en Planes.
    if USDT_ICON_IMAGE.exists():
        try:
            with open(USDT_ICON_IMAGE, "rb") as photo:
                await query.message.reply_photo(photo=photo)
        except Exception as e:
            print(f"⚠️ No se pudo enviar el icono USDT TRC20: {e}")

    await query.edit_message_text(texto, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))

async def select_plan(query, amount):
    user_id = query.from_user.id
    row = get_user(user_id)
    if not row:
        ensure_user(query.from_user)

    if amount not in INVESTMENT_PLANS:
        await query.answer("Plan no disponible.", show_alert=True)
        return

    # REGLA FUNDAMENTAL: cada selección de plan inicia un depósito NUEVO
    # por el 100% del importe del plan. Nunca se descuenta saldo, ganancias,
    # depósitos anteriores ni otros planes para calcular el nuevo depósito.
    conn = db()
    pending = conn.execute("""
        SELECT COUNT(*) AS c
        FROM depositos
        WHERE telegram_id = ?
          AND estado = 'pendiente'
          AND COALESCE(plan_monto, 0) = ?
    """, (user_id, amount)).fetchone()["c"]
    conn.close()

    pending_text = (
        f"\n\n⏳ Ya tienes *{pending} depósito(s) pendiente(s)* de este mismo plan. "
        "Eso no cambia el nuevo depósito: este también será por el importe completo."
    ) if pending else ""

    await query.edit_message_text(
        "💎 *NUEVO PLAN DE INVERSIÓN*\n\n"
        f"Plan seleccionado: *{money(amount)} USDT*\n"
        f"Monto exacto a depositar: *{money(amount)} USDT*\n\n"
        "🔒 Este depósito es independiente de todos los anteriores.\n"
        "El saldo disponible, las ganancias acumuladas, otros depósitos y otros planes "
        "NO se descuentan para calcular este importe.\n\n"
        "Si vuelves a seleccionar este mismo plan, se crea otro depósito independiente "
        "por el importe completo del plan."
        + pending_text,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(f"💰 Depositar {money(amount)} USDT", callback_data=f"deposit_plan_{amount}")],
            [InlineKeyboardButton("⬅️ Atrás", callback_data="user_plans"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
        ])
    )


async def confirm_plan_investment(query, amount):
    # Compatibilidad con botones antiguos: busca un depósito disponible del importe exacto.
    user_id = query.from_user.id
    conn = db()
    row = conn.execute("""
        SELECT id FROM depositos
        WHERE telegram_id = ? AND estado = 'aprobado'
          AND COALESCE(plan_monto, 0) = ? AND inversion_id IS NULL
        ORDER BY id ASC LIMIT 1
    """, (user_id, amount)).fetchone()
    conn.close()
    if not row:
        await query.answer("No hay un depósito aprobado disponible para este plan.", show_alert=True)
        return
    await invest_available_plan(query, row["id"])


async def invest_available_plan(query, deposit_id):
    user_id = query.from_user.id
    conn = db()
    row = conn.execute("""
        SELECT id, monto, plan_monto, inversion_id
        FROM depositos
        WHERE id = ? AND telegram_id = ? AND estado = 'aprobado'
    """, (deposit_id, user_id)).fetchone()

    if not row or row["inversion_id"] is not None:
        conn.close()
        await query.answer("Este plan ya fue invertido o no está disponible.", show_alert=True)
        return

    amount = float(row["plan_monto"] or row["monto"])
    balance_row = conn.execute("SELECT saldo FROM usuarios WHERE telegram_id = ?", (user_id,)).fetchone()
    balance = float(balance_row["saldo"]) if balance_row else 0.0
    if balance < amount:
        conn.close()
        await query.answer(
            f"El saldo disponible ({money(balance)} USDT) no alcanza para invertir este plan de {money(amount)} USDT.",
            show_alert=True
        )
        return

    now = now_iso()
    cur = conn.execute("""
        INSERT INTO inversiones (
            telegram_id, plan, capital, ganancia_acumulada,
            tasa_diaria, multiplicador_objetivo, estado,
            fecha_inicio, ultimo_calculo
        ) VALUES (?, ?, ?, 0, 0, 2.0, 'activa', ?, ?)
    """, (user_id, f"Plan {money(amount)} USDT", amount, now, now))
    investment_id = cur.lastrowid

    conn.execute("""
        UPDATE usuarios
        SET saldo = saldo - ?, invertido = invertido + ?
        WHERE telegram_id = ?
    """, (amount, amount, user_id))
    conn.execute("UPDATE depositos SET inversion_id = ? WHERE id = ?", (investment_id, deposit_id))
    bonus, referrer_id, referral_plan_number = credit_referral_bonus(conn, user_id, amount, investment_id)
    multilevel_bonuses = credit_multilevel_referral_bonuses(conn, user_id, amount, investment_id)
    conn.commit()
    conn.close()

    for beneficiary_id, multilevel_bonus, distance in multilevel_bonuses:
        try:
            await query.get_bot().send_message(
                chat_id=beneficiary_id,
                text=("🎁 *BONO MULTINIVEL ACREDITADO*\\n\\n"
                      f"Has recibido *{money(multilevel_bonus)} USDT* (0,1%) por el primer plan de inversión de un usuario de tu red, situado a {distance} niveles de distancia."),
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"Error notificando bono multinivel: {e}")

    add_movement(user_id, "inversion", amount, f"Inversión creada: Plan {money(amount)} USDT")

    # Anuncio opcional en el canal: solo después de registrar la inversión activa.
    if INVESTMENT_CHANNEL_ID:
        try:
            public_user = (query.from_user.username or "").strip()
            public_name = f"@{public_user}" if public_user else "Un usuario"
            await query.get_bot().send_message(
                chat_id=INVESTMENT_CHANNEL_ID,
                text=(
                    "📈 NUEVA INVERSIÓN\n\n"
                    f"👤 Usuario: {public_name}\n"
                    f"💰 Importe invertido: {money(amount)} USDT\n"
                    f"🆔 Operación: #{investment_id}\n"
                    f"📅 Fecha: {datetime.now(ZoneInfo(BACKUP_TIMEZONE)).strftime('%d/%m/%Y %H:%M')}"
                )
            )
        except Exception as e:
            print(f"Error publicando nueva inversión en el canal: {e}")

    if bonus and referrer_id:
        try:
            await query.get_bot().send_message(chat_id=referrer_id, text=("🎁 *BONO DE REFERIDO ACREDITADO*\n\n" f"Has recibido *{money(bonus)} USDT* por el *Plan {referral_plan_number}* de *{money(amount)} USDT* realizado por un usuario que se registró con tu enlace."), parse_mode="Markdown")
        except Exception as e:
            print(f"Error notificando bono de referido: {e}")

    await query.edit_message_text(
        "✅ *INVERSIÓN CREADA*\n\n"
        f"Plan: *{money(amount)} USDT*\n"
        "El depósito aprobado fue utilizado para activar este plan.\n"
        f"Capital invertido: *{money(amount)} USDT*\n"
        f"Ganancia inicial: *0.00 USDT*\n"
        "📅 Rendimiento diario: *variable* según la cuota seleccionada por el administrador.\n\n"
        "Este plan es independiente de tus demás planes y depósitos.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📈 Ver inversiones", callback_data="user_history_investments")],
            [InlineKeyboardButton("💎 Elegir otro Plan", callback_data="user_plans")],
            [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
        ])
    )


async def start_plan_deposit(query, context, plan_amount):
    context.user_data.clear()
    context.user_data["manual_flow"] = "deposit_tx_fixed"
    # IMPORTANTE: cada nuevo plan exige el 100% del importe del plan.
    # Nunca se resta saldo de depósitos anteriores.
    context.user_data["deposit_amount"] = float(plan_amount)
    context.user_data["deposit_plan_amount"] = float(plan_amount)
    await query.edit_message_text(
        "💰 *DEPÓSITO DEL PLAN*\n\n"
        f"Plan seleccionado: *{money(plan_amount)} USDT*\n"
        f"Monto exacto a depositar: *{money(plan_amount)} USDT*\n\n"
        "Este depósito es independiente de cualquier depósito anterior. No se descuenta ni se completa con tu saldo anterior.\n\n"
        "🟢 *WALLET DE DEPÓSITO*\n"
        f"`{USDT_TRC20_ADDRESS or 'NO CONFIGURADA'}`\n\n"
        "Realiza el depósito por el monto indicado y después envía aquí el TXID. No necesitas escribir la cantidad.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⬅️ Atrás", callback_data="user_plans"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
        ])
    )


# =========================================================
# INVERSIONES
# =========================================================

def investment_summary(telegram_id):
    conn = db()
    rows = conn.execute("""
        SELECT *
        FROM inversiones
        WHERE telegram_id = ?
        ORDER BY id DESC
    """, (telegram_id,)).fetchall()
    conn.close()
    return rows


async def show_investments(query):
    user_id = query.from_user.id
    row = get_user(user_id)
    if not row:
        ensure_user(query.from_user)
        row = get_user(user_id)
    rows = investment_summary(user_id)
    # Numeración estable según el orden en que cada inversión fue activada.
    plan_numbers = {inv["id"]: idx + 1 for idx, inv in enumerate(sorted(rows, key=lambda r: r["id"]))}

    conn = db()
    total_deposited = conn.execute("SELECT COALESCE(SUM(monto), 0) AS s FROM depositos WHERE telegram_id=? AND estado='aprobado'", (user_id,)).fetchone()["s"]
    active_invested = conn.execute("SELECT COALESCE(SUM(capital), 0) AS s FROM inversiones WHERE telegram_id=? AND estado='activa'", (user_id,)).fetchone()["s"]
    total_gains = conn.execute("SELECT COALESCE(SUM(ganancia_acumulada), 0) AS s FROM inversiones WHERE telegram_id=?", (user_id,)).fetchone()["s"]
    available_plans = conn.execute("""
        SELECT id, plan_monto, monto
        FROM depositos
        WHERE telegram_id=? AND estado='aprobado'
          AND COALESCE(plan_monto, 0) > 0
          AND inversion_id IS NULL
        ORDER BY id ASC
    """, (user_id,)).fetchall()
    conn.close()

    balance = float(row["saldo"]) if row else 0.0

    # Primero se muestran los planes activos; después, el resumen de la cuenta.
    lines = ["📈 *MIS INVERSIONES*", ""]

    active_rows = sorted((inv for inv in rows if inv["estado"] == "activa"), key=lambda r: r["id"])
    if active_rows:
        lines += ["🔥 *PLANES ACTIVOS*", ""]
        for inv in active_rows:
            capital = float(inv["capital"])
            gain = float(inv["ganancia_acumulada"])
            target_profit = capital
            progress = min(100.0, gain / target_profit * 100) if target_profit else 0.0
            lines.append(
                f"💎 *Plan {plan_numbers.get(inv['id'], 1)} — {money(capital)} USDT*\n"
                f"Capital: {money(capital)} USDT\n"
                f"Ganancia: {money(gain)} USDT\n"
                f"Progreso hacia el 200%: {progress:.2f}%\n"
                f"Estado: 🟢 Activa\n"
            )
    else:
        lines += ["🔥 *PLANES ACTIVOS*", "", "No tienes planes activos actualmente.", ""]

    lines += [
        "📊 *RESUMEN DE LA CUENTA*", "",
        f"💰 Total depositado aprobado: *{money(total_deposited)} USDT*",
        f"💳 Saldo disponible: *{money(balance)} USDT*",
        f"📊 Capital actualmente invertido: *{money(active_invested)} USDT*",
        f"💵 Ganancia acumulada: *{money(total_gains)} USDT*",
        "📅 Rendimiento diario: *variable* según la cuota seleccionada por el administrador.",
        ""
    ]

    if available_plans:
        lines += ["💎 *PLANES DISPONIBLES PARA INVERTIR*", ""]
        for dep in available_plans:
            amount = float(dep["plan_monto"] or dep["monto"])
            lines.append(f"• 💎 Plan disponible — {money(amount)} USDT")
        lines.append("")

    completed_rows = sorted((inv for inv in rows if inv["estado"] != "activa"), key=lambda r: r["id"])
    if completed_rows:
        lines += ["📚 *HISTORIAL DE PLANES COMPLETADOS*", ""]
        for inv in completed_rows:
            capital = float(inv["capital"])
            gain = float(inv["ganancia_acumulada"])
            lines.append(
                f"• Plan {plan_numbers.get(inv['id'], 1)} — {inv['plan']} — Capital: {money(capital)} USDT — "
                f"Ganancia: {money(gain)} USDT — Estado: {inv['estado']}"
            )

    buttons = []
    # Cada depósito aprobado que todavía no se ha invertido tiene su propio botón.
    for dep in available_plans:
        amount = float(dep["plan_monto"] or dep["monto"])
        buttons.append([InlineKeyboardButton(
            f"🚀 Invertir Plan {money(amount)} USDT",
            callback_data=f"invest_deposit_{dep['id']}"
        )])
    buttons.append([InlineKeyboardButton("💎 Elegir otro Plan de Inversión", callback_data="user_plans")])
    buttons.append([InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")])
    await query.edit_message_text("\n".join(lines), parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))

async def show_available_plans(query):
    """Muestra únicamente los depósitos aprobados que todavía no se han invertido."""
    user_id = query.from_user.id
    conn = db()
    rows = conn.execute("""
        SELECT id, plan_monto, monto
        FROM depositos
        WHERE telegram_id = ?
          AND estado = 'aprobado'
          AND COALESCE(plan_monto, 0) > 0
          AND inversion_id IS NULL
        ORDER BY id ASC
    """, (user_id,)).fetchall()
    conn.close()

    if not rows:
        await query.edit_message_text(
            "🚀 *INVERTIR PLAN*\n\n"
            "No tienes ningún plan depositado y aprobado por el administrador "
            "pendiente de inversión.\n\n"
            "Cuando un depósito sea aprobado, aparecerá aquí automáticamente "
            "para que puedas activarlo.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💰 Depositar / Ver Planes", callback_data="user_plans")],
                [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
            ])
        )
        return

    lines = [
        "🚀 *PLANES DISPONIBLES PARA INVERTIR*",
        "",
        "Estos son los depósitos que ya fueron aprobados por el administrador "
        "y todavía no han sido convertidos en una inversión:",
        ""
    ]
    buttons = []
    for row in rows:
        amount = float(row["plan_monto"] or row["monto"])
        lines.append(f"💎 Plan disponible: *{money(amount)} USDT*")
        buttons.append([InlineKeyboardButton(
            f"🚀 Invertir Plan {money(amount)} USDT",
            callback_data=f"invest_deposit_{row['id']}"
        )])

    buttons.append([InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")])
    await query.edit_message_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(buttons)
    )


async def create_investment(query):
    user_id = query.from_user.id
    row = get_user(user_id)

    if not row:
        ensure_user(query.from_user)
        row = get_user(user_id)
    if not row:
        await query.edit_message_text("⚠️ No se pudo cargar tu cuenta.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]]))
        return

    balance = float(row["saldo"])

    if balance < MIN_INVESTMENT:
        await query.edit_message_text(
            "⚠️ *SALDO INSUFICIENTE*\n\n"
            f"Saldo disponible: {money(balance)} USDT\n"
            f"Mínimo para invertir: {money(MIN_INVESTMENT)} USDT\n\n"
            "Primero realiza un depósito y espera su aprobación.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💰 Depositar", callback_data="user_deposit")],
                [InlineKeyboardButton("⬅️ Volver", callback_data="user_history_investments")]
            ])
        )
        return

    # Para evitar inversiones accidentales, mostramos confirmación.
    await query.edit_message_text(
        "🚀 *CONFIRMAR INVERSIÓN*\n\n"
        f"Plan: *Saldo disponible completo*\n"
        f"Saldo disponible: *{money(balance)} USDT*\n"
        "Rendimiento diario: *variable* según la cuota seleccionada por el administrador.\n"
        f"Objetivo configurado: *{TARGET_MULTIPLIER:.2f}x*\n\n"
        "La inversión utilizará el saldo disponible completo.\n\n"
        "⚠️ Estos son parámetros del sistema, no una garantía de resultado.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "✅ Confirmar inversión",
                callback_data="user_confirm_invest"
            )],
            [InlineKeyboardButton("❌ Cancelar", callback_data="user_history_investments")]
        ])
    )


async def confirm_investment(query):
    user_id = query.from_user.id
    conn = db()

    row = conn.execute(
        "SELECT saldo FROM usuarios WHERE telegram_id = ?",
        (user_id,)
    ).fetchone()

    if not row:
        conn.close()
        return

    amount = float(row["saldo"])

    if amount < MIN_INVESTMENT:
        conn.close()
        await query.answer(
            "Saldo insuficiente.",
            show_alert=True
        )
        return

    if amount > MAX_INVESTMENT:
        amount = MAX_INVESTMENT

    conn.execute("""
        UPDATE usuarios
        SET saldo = saldo - ?, invertido = invertido + ?
        WHERE telegram_id = ?
    """, (amount, amount, user_id))

    conn.execute("""
        INSERT INTO inversiones (
            telegram_id, plan, capital, ganancia_acumulada,
            tasa_diaria, multiplicador_objetivo,
            estado, fecha_inicio, ultimo_calculo
        )
        VALUES (?, ?, ?, 0, 0, ?, 'activa', ?, ?)
    """, (
        user_id,
        PLAN_NAME,
        amount,
        TARGET_MULTIPLIER,
        now_iso(),
        now_iso()
    ))

    conn.commit()
    conn.close()

    add_movement(
        user_id,
        "inversion",
        amount,
        f"Inversión creada: {PLAN_NAME}"
    )

    await query.edit_message_text(
        "✅ *INVERSIÓN CREADA*\n\n"
        f"Plan: *{PLAN_NAME}*\n"
        f"Capital: *{money(amount)} USDT*\n"
        "📊 Rendimiento diario: *variable según la cuota seleccionada por el administrador*\n\n"
        "La inversión ya aparece en tu panel.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📈 Ver inversiones", callback_data="user_history_investments")],
            [InlineKeyboardButton("🏠 Menú principal", callback_data="user_home")]
        ])
    )


# =========================================================
# CUOTAS Y GANANCIAS
# =========================================================
def parse_quota(value):
    """Convierte 0,30 / 0.30 / 30 en porcentaje. Devuelve 0.003 para 0,30%."""
    try:
        raw = str(value).strip().replace("%", "").replace(",", ".")
        n = float(raw)
    except (TypeError, ValueError):
        raise ValueError("Cuota inválida.")
    # La interfaz usa 0,25 ... 1,00 para representar porcentajes.
    if n <= 0 or n > 1.0:
        raise ValueError("La cuota debe estar entre 0,25% y 1,00%.")
    return n / 100.0


def quota_label(rate_decimal):
    # Etiqueta visible fija: 0,25%, 0,30%, ..., 1,00%.
    # rate_decimal interno es 0.0025 para 0,25%, 0.0030 para 0,30%, etc.
    pct = round(rate_decimal * 100, 2)
    for value, label in DAILY_QUOTA_LABELS.items():
        if abs(pct - value) < 0.0001:
            return label
    return f"{pct:.2f}%".replace(".", ",")


def get_current_quota_decimal():
    conn = db()
    row = conn.execute("SELECT valor FROM sistema WHERE clave='cuota_diaria_actual'").fetchone()
    conn.close()
    try:
        value = float(row["valor"]) if row and str(row["valor"]).strip() else 0.0
        return value
    except Exception:
        return 0.0


def set_current_quota(rate_decimal):
    conn = db()
    conn.execute("INSERT OR REPLACE INTO sistema(clave,valor) VALUES('cuota_diaria_actual',?)", (str(rate_decimal),))
    conn.commit(); conn.close()


def process_daily_quota(rate_decimal):
    """Acredita una sola cuota por día. rate_decimal es 0.003 para 0,30%."""
    global LAST_DAILY_PROFITS
    LAST_DAILY_PROFITS = {}
    try:
        tz = ZoneInfo(PROFIT_TIMEZONE)
    except Exception:
        tz = timezone.utc
    local_now = datetime.now(tz)
    # Por defecto, las ganancias se acreditan de lunes a viernes.
    # El administrador puede habilitar excepcionalmente sábado y domingo
    # mediante /fin_de_semana_on.
    weekend_enabled = get_system_value("acreditacion_fin_de_semana", "0") == "1"
    if local_now.weekday() >= 5 and not weekend_enabled:
        return 0, 0.0, {}, False, "weekend_disabled"
    date_key = local_now.date().isoformat()
    conn = db()
    if conn.execute("SELECT 1 FROM pagos_diarios WHERE fecha=?", (date_key,)).fetchone():
        conn.close()
        return 0, 0.0, {}, True, "already"
    rows = conn.execute("SELECT * FROM inversiones WHERE estado='activa'").fetchall()
    processed = 0; total_profit = 0.0; credited_by_user = {}; details_by_user = {}
    for inv in rows:
        capital = float(inv["capital"]); accumulated = float(inv["ganancia_acumulada"])
        target_profit = max(0.0, capital * (float(inv["multiplicador_objetivo"]) - 1.0))
        remaining = max(0.0, target_profit - accumulated)
        profit = min(capital * rate_decimal, remaining)
        if profit <= 0:
            conn.execute("UPDATE inversiones SET estado='completada', ultimo_calculo=? WHERE id=?", (now_iso(), inv["id"]))
            continue
        conn.execute("UPDATE inversiones SET ganancia_acumulada=ganancia_acumulada+?, tasa_diaria=?, ultimo_calculo=? WHERE id=?", (profit, rate_decimal, now_iso(), inv["id"]))
        conn.execute("UPDATE usuarios SET ganancias=ganancias+?, ganancias_disponibles=ganancias_disponibles+?, saldo=saldo+? WHERE telegram_id=?", (profit, profit, profit, inv["telegram_id"]))
        conn.execute("INSERT INTO movimientos(telegram_id,tipo,monto,descripcion,fecha) VALUES(?,?,?,?,?)", (inv["telegram_id"], "ganancia", profit, f"Cuota diaria {quota_label(rate_decimal)} inversión #{inv['id']}", now_iso()))
        if accumulated + profit >= target_profit - 1e-12:
            conn.execute("UPDATE inversiones SET estado='completada' WHERE id=?", (inv["id"],))
        processed += 1; total_profit += profit
        uid = int(inv["telegram_id"]); credited_by_user[uid] = credited_by_user.get(uid, 0.0) + profit
        plan_number = conn.execute(
            "SELECT COUNT(*) AS c FROM inversiones WHERE telegram_id=? AND id<=?",
            (uid, inv["id"])
        ).fetchone()["c"]
        details_by_user.setdefault(uid, []).append((f"Plan {plan_number} — {money(capital)} USDT", profit))
    conn.execute("INSERT INTO pagos_diarios(fecha,fecha_proceso,total,inversiones,cuota) VALUES(?,?,?,?,?)", (date_key, now_iso(), total_profit, processed, rate_decimal))
    conn.commit(); conn.close()
    LAST_DAILY_PROFITS = credited_by_user
    return processed, total_profit, credited_by_user, False, details_by_user


async def send_daily_quota_notifications(application, credited_by_user, rate_decimal, details_by_user=None):
    sent = 0
    image = IMAGES_DIR / (f"{rate_decimal * 100:.2f}".replace(".", ",") + ".jpg")
    details_by_user = details_by_user or {}
    for user_id, profit in credited_by_user.items():
        lines = []
        for plan, plan_profit in details_by_user.get(user_id, []):
            lines.append(f"• *{plan}*: +{money(plan_profit)} USDT")
        if details_by_user.get(user_id):
            ordered_details = sorted(
                details_by_user[user_id],
                key=lambda item: int(str(item[0]).split()[1]) if str(item[0]).startswith("Plan ") else 999999
            )
            lines = [f"• *{plan}*: +{money(plan_profit)} USDT" for plan, plan_profit in ordered_details]
        detail_text = "\n".join(lines) if lines else f"• Ganancia: +{money(profit)} USDT"
        caption = (f"✅ *GANANCIAS DEL DÍA ACREDITADAS*\n\n"
                   f"📊 Cuota aplicada: *{quota_label(rate_decimal)}*\n\n"
                   "📋 *Detalle por plan:*\n" + detail_text + "\n\n"
                   f"💰 *TOTAL DE GANANCIA ACREDITADA: +{money(profit)} USDT*\n\n"
                   "La ganancia ya fue acreditada en tu cuenta.")
        if await send_image_to_user(application.bot, user_id, image, caption):
            sent += 1
    return sent


def _quota_estimate_for_pct(pct):
    report = sustainability_report((float(pct) / 100.0))
    if not report:
        return 0.0
    return float(report.get("quota_base", 0.0)) * (float(pct) / 100.0)

def _small_button_amount(value):
    """Importe uniforme para la segunda línea de los botones de cuotas."""
    return f"{money(value)} USDT"


def _inline_button_with_style(text, callback_data, style=None):
    """Usa estilos de Bot API 9.4; mantiene compatibilidad con PTB anterior."""
    if not style:
        return InlineKeyboardButton(text, callback_data=callback_data)
    try:
        return InlineKeyboardButton(text, callback_data=callback_data, style=style)
    except TypeError:
        return InlineKeyboardButton(text, callback_data=callback_data, api_kwargs={"style": style})


def _recent_quota_styles():
    today = datetime.strptime(local_today_str(), "%Y-%m-%d").date()
    date_styles = {
        today.strftime("%Y-%m-%d"): "success",                    # hoy: verde
        (today - timedelta(days=1)).strftime("%Y-%m-%d"): "danger",   # ayer: rojo
        (today - timedelta(days=2)).strftime("%Y-%m-%d"): "primary", # anteayer: azul
    }
    conn = db()
    rows = conn.execute(
        "SELECT fecha,cuota FROM pagos_diarios WHERE fecha IN (?,?,?) ORDER BY fecha DESC",
        tuple(date_styles.keys()),
    ).fetchall()
    conn.close()
    styles = {}
    for item in rows:
        pct = round(float(item["cuota"] or 0) * 100.0, 2)
        if pct not in styles:
            styles[pct] = date_styles[str(item["fecha"])]
    return styles


def quota_keyboard(selected_pct=None, selected_amount=None, selected_callback=None):
    """Teclado limpio: porcentajes normales o una previsualización temporal."""
    buttons = []
    selected_pct = None if selected_pct is None else round(float(selected_pct), 2)
    options = list(DAILY_QUOTA_OPTIONS)
    for start in range(0, len(options), 3):
        row = []
        for pct in options[start:start + 3]:
            selected = selected_pct is not None and round(float(pct), 2) == selected_pct
            label = f"{money(selected_amount or 0)} USDT" if selected else DAILY_QUOTA_LABELS[pct]
            callback = selected_callback if selected and selected_callback else f"quota_{int(round(pct*100))}"
            row.append(_inline_button_with_style(
                label, callback, "success" if selected else None
            ))
        buttons.append(row)
    buttons.append([InlineKeyboardButton("📅 Cuotas Mensuales", callback_data="monthly_quotas")])
    buttons.append([InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")])
    return InlineKeyboardMarkup(buttons)


async def _restore_daily_quota_keyboard(bot, chat_id, message_id, application=None, token=None):
    await asyncio.sleep(10)
    key = f"{chat_id}:{message_id}"
    active = (application.bot_data.get("_quota_preview_active", {}) if application else {})
    if token is not None and active.get(key) != token:
        return
    active.pop(key, None)
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=quota_keyboard()
        )
    except Exception as exc:
        print(f"⚠️ No se pudo restaurar el teclado de cuotas: {exc}")


def quota_final_confirmation_keyboard(rate_decimal):
    code = int(round(float(rate_decimal) * 10000))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar y enviar cuota", callback_data=f"confirmquota_{code}")],
        [InlineKeyboardButton("❌ Cancelar", callback_data="cancel_quota_preview")],
    ])


def _estimated_daily_payout(rate_decimal):
    """Calcula el pago estimado con la misma regla de límite por objetivo que el pago real."""
    conn = db()
    try:
        rows = conn.execute(
            "SELECT capital, ganancia_acumulada, multiplicador_objetivo "
            "FROM inversiones WHERE estado='activa'"
        ).fetchall()
    finally:
        conn.close()
    total = 0.0
    count = 0
    for row in rows:
        capital = float(row["capital"] or 0)
        accumulated = float(row["ganancia_acumulada"] or 0)
        target = max(0.0, capital * (float(row["multiplicador_objetivo"] or 1) - 1.0))
        remaining = max(0.0, target - accumulated)
        amount = min(capital * float(rate_decimal), remaining)
        if amount > 0:
            total += amount
            count += 1
    return total, count


def _quota_from_movement_description(desc):
    m = re.search(r"Cuota diaria\s+([0-9]+(?:,[0-9]+)?)%", desc or "")
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(",", ".")) / 100.0
    except Exception:
        return 0.0


def _daily_user_gain_history(telegram_id):
    conn = db()
    rows = conn.execute(
        "SELECT fecha,monto,descripcion FROM movimientos WHERE telegram_id=? AND tipo='ganancia' ORDER BY fecha ASC, id ASC",
        (telegram_id,)
    ).fetchall()
    conn.close()
    grouped = {}
    for r in rows:
        try:
            dt = datetime.fromisoformat(r['fecha'])
            day = dt.astimezone(ZoneInfo(PROFIT_TIMEZONE)).date().isoformat()
        except Exception:
            day = str(r['fecha'])[:10]
        q = _quota_from_movement_description(r['descripcion'])
        g = grouped.setdefault(day, {'total':0.0, 'quota':q})
        g['total'] += float(r['monto'] or 0)
        if q:
            g['quota'] = q
    return grouped


async def show_admin_history_menu(query):
    """Menú único para todas las consultas históricas por ID de usuario."""
    await query.edit_message_text(
        "📜 *HISTORIAL GENERAL*\n\n"
        "Selecciona qué historial quieres consultar e introduce el ID de Telegram del usuario:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📊 Ganancias Diarias por ID", callback_data="admin_history_daily")],
            [InlineKeyboardButton("🎁 Ganancias por Referidos Directos", callback_data="admin_history_ref_direct")],
            [InlineKeyboardButton("🌐 Ganancias por Referidos Indirectos", callback_data="admin_history_ref_indirect")],
            [InlineKeyboardButton("📥 Depósitos por ID", callback_data="admin_history_deposits")],
            [InlineKeyboardButton("📤 Retiros por ID", callback_data="admin_history_withdrawals")],
            [InlineKeyboardButton("📈 Inversiones por ID", callback_data="admin_history_investments")],
            [InlineKeyboardButton("⬅️ Panel Admin", callback_data="admin_home")],
        ])
    )


async def _send_admin_history(query, text, back_callback, back_label):
    """Envía todo el historial, dividido en mensajes si supera el límite de Telegram."""
    chunks = [text[i:i+3800] for i in range(0, len(text), 3800)] or [text]
    await query.edit_message_text(chunks[0], parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton(f"⬅️ {back_label}", callback_data=back_callback)],
        [InlineKeyboardButton("🏠 Panel", callback_data="admin_home")]
    ]))
    for extra in chunks[1:]:
        await query.message.reply_text(extra, parse_mode="Markdown")

async def show_admin_user_daily_gains(query, telegram_id):
    """Mismo formato que el historial diario del usuario: fecha, plan, cuota y ganancia."""
    conn = db()
    user = conn.execute(
        "SELECT nombre, username FROM usuarios WHERE telegram_id=?", (telegram_id,)
    ).fetchone()
    if not user:
        conn.close()
        await query.edit_message_text(
            "⚠️ No se encontró ningún usuario con ese ID.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Historial General", callback_data="admin_history_general")]])
        )
        return

    rows = conn.execute(
        "SELECT id, fecha, monto, descripcion FROM movimientos "
        "WHERE telegram_id=? AND tipo='ganancia' ORDER BY fecha ASC, id ASC",
        (telegram_id,)
    ).fetchall()
    investments = {
        int(r["id"]): r for r in conn.execute(
            "SELECT id, capital FROM inversiones WHERE telegram_id=?", (telegram_id,)
        ).fetchall()
    }
    plan_numbers = {}
    for idx, r in enumerate(conn.execute(
        "SELECT id FROM inversiones WHERE telegram_id=? ORDER BY id ASC", (telegram_id,)
    ).fetchall(), 1):
        plan_numbers[int(r["id"])] = idx
    conn.close()

    lines = [
        "📊 *HISTORIAL DE GANANCIAS DIARIAS*", "",
        f"👤 Nombre: *{user['nombre'] or '-'}*",
        f"👤 Usuario: @{user['username'] or '-'}",
        f"🆔 ID: `{telegram_id}`", "",
        "📌 Detalle de cada acreditación por fecha y por plan:", ""
    ]
    if not rows:
        lines.append("No tiene ganancias diarias acreditadas todavía.")
        await _send_admin_history(query, "\n".join(lines), "admin_history_general", "Historial General")
        return

    grouped, by_day = [], {}
    for r in rows:
        raw_date = str(r["fecha"])
        try:
            dt = datetime.fromisoformat(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            local_dt = dt.astimezone(ZoneInfo(PROFIT_TIMEZONE))
            day_key = local_dt.date().isoformat()
            day_label = local_dt.strftime("%d-%m-%y")
            time_label = local_dt.strftime("%H:%M:%S")
        except Exception:
            day_key = raw_date[:10]
            day_label = raw_date[:10]
            time_label = raw_date[11:19] if len(raw_date) >= 19 else "-"

        item = by_day.get(day_key)
        if item is None:
            item = {"day": day_label, "time": time_label, "items": [], "total": 0.0}
            by_day[day_key] = item
            grouped.append(item)

        amount = float(r["monto"] or 0)
        quota = _quota_from_movement_description(r["descripcion"])
        match = re.search(r"inversi[oó]n\s+#(\d+)", r["descripcion"] or "", re.IGNORECASE)
        investment_id = int(match.group(1)) if match else None
        inv = investments.get(investment_id) if investment_id is not None else None
        plan_number = plan_numbers.get(investment_id) if inv else None
        capital = float(inv["capital"] or 0) if inv else 0.0
        item["total"] += amount
        item["items"].append({"plan_number": plan_number, "capital": capital, "quota": quota, "amount": amount})

    grand_total = 0.0
    for item in grouped:
        grand_total += item["total"]
        lines.append(f"📅 *{item['day']}*")
        lines.append(f"🕐 *Hora: {item['time']}*")
        lines.append("")
        for detail in item["items"]:
            plan_text = (
                f"Plan {detail['plan_number']} de {money(detail['capital'])} USDT"
                if detail["plan_number"] is not None else "Plan no identificado"
            )
            quota_text = f"{detail['quota']*100:.2f}%" if detail["quota"] else "No registrada"
            lines.append(
                f"🔹 *{plan_text} — cuota {quota_text} — ganancias {money(detail['amount'])} USDT*"
            )
        lines += ["", "━━━━━━━━━━━━", f"💵 *TOTAL DEL DÍA: {money(item['total'])} USDT*", ""]
    lines += ["━━━━━━━━━━━━", f"💰 *TOTAL HISTÓRICO DE GANANCIAS: {money(grand_total)} USDT*"]
    await _send_admin_history(query, "\n".join(lines), "admin_history_general", "Historial General")

async def show_admin_referral_history(query, telegram_id, indirect=False):
    """Muestra las acreditaciones históricas de bonos directos o indirectos de un usuario."""
    user = _user_identity(telegram_id)
    if not user:
        await query.edit_message_text(
            "⚠️ No se encontró ningún usuario con ese ID.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Historial General", callback_data="admin_history_general")]])
        )
        return
    movement_type = "bono_referido_multinivel" if indirect else "bono_referido"
    title = "GANANCIAS POR REFERIDOS INDIRECTOS" if indirect else "GANANCIAS POR REFERIDOS DIRECTOS"
    conn = db()
    rows = conn.execute(
        "SELECT fecha,monto,descripcion FROM movimientos WHERE telegram_id=? AND tipo=? ORDER BY fecha ASC, id ASC",
        (telegram_id, movement_type)
    ).fetchall()
    conn.close()
    lines = [f"🎁 *HISTORIAL DE {title}*", "",
             f"👤 Nombre: *{user['nombre'] or '-'}*",
             f"👤 Usuario: @{user['username'] or '-'}",
             f"🆔 ID: `{telegram_id}`", ""]
    total = 0.0
    if not rows:
        lines.append("No tiene ganancias de este tipo registradas todavía.")
    for row in rows:
        amount = float(row["monto"] or 0)
        total += amount
        date_label, time_label = format_date_time(row["fecha"])
        lines.extend(["🎁 *Bono acreditado*", f"📅 Fecha: *{date_label}*",
                      f"🕐 Hora: *{time_label}*", f"💰 Monto: *{money(amount)} USDT*"])
        if row["descripcion"]:
            lines.append(f"📌 Detalle: {row['descripcion']}")
        lines.append("")
    lines.extend(["━━━━━━━━━━━━", f"💵 *TOTAL HISTÓRICO: {money(total)} USDT*"])
    await _send_admin_history(query, "\n".join(lines), "admin_history_general", "Historial General")


async def show_admin_deposit_history(query, telegram_id):
    user=_user_identity(telegram_id)
    if not user:
        await query.edit_message_text("⚠️ No se encontró ningún usuario con ese ID.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Historial General",callback_data="admin_history_general")]])); return
    rows=_history_rows('depositos',telegram_id,'fecha ASC, id ASC')
    lines=["📥 *HISTORIAL COMPLETO DE DEPÓSITOS*","",f"👤 Nombre: *{user['nombre'] or '-'}*",f"👤 Usuario: @{user['username'] or '-'}",f"🆔 ID: `{telegram_id}`","","📌 *Todos los depósitos registrados, desde el primero hasta el último:*",""]
    total=0.0
    if not rows: lines.append("No hay depósitos registrados.")
    for idx,r in enumerate(rows,1):
        amount=float(r['monto'] or 0); total+=amount
        lines += ["📥 *Depósito*",f"📅 Fecha: *{format_date_time(r['fecha'])[0]}*", f"🕐 Hora: *{format_date_time(r['fecha'])[1]}*",f"💰 Monto: *{money(amount)} USDT*",f"📌 Estado: *{r['estado']}*"]
        if r['tx_hash']: lines.append(f"🔗 TX: `{r['tx_hash']}`")
        lines.append("")
    lines += ["━━━━━━━━━━━━",f"💵 *TOTAL HISTÓRICO DE DEPÓSITOS: {money(total)} USDT*"]
    await _send_admin_history(query,'\n'.join(lines),"admin_history_general","Historial General")

async def show_admin_withdraw_history(query, telegram_id):
    user=_user_identity(telegram_id)
    if not user:
        await query.edit_message_text("⚠️ No se encontró ningún usuario con ese ID.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Historial General",callback_data="admin_history_general")]])); return
    rows=_history_rows('retiros',telegram_id,'fecha ASC, id ASC')
    lines=["📤 *HISTORIAL COMPLETO DE RETIROS*","",f"👤 Nombre: *{user['nombre'] or '-'}*",f"👤 Usuario: @{user['username'] or '-'}",f"🆔 ID: `{telegram_id}`","","📌 *Todos los retiros registrados, desde el primero hasta el último:*",""]
    total=0.0
    if not rows: lines.append("No hay retiros registrados.")
    for r in rows:
        amount=float(r['monto'] or 0); fee=round(amount*WITHDRAWAL_FEE_RATE,2); net=round(amount-fee,2); total+=amount
        lines += ["📤 *Retiro*",f"📅 Fecha: *{format_date_time(r['fecha'])[0]}*", f"🕐 Hora: *{format_date_time(r['fecha'])[1]}*",f"💰 Monto solicitado: *{money(amount)} USDT*",f"📉 Comisión (3%): *{money(fee)} USDT*",f"💵 Neto a recibir: *{money(net)} USDT*",f"📌 Estado: *{r['estado']}*",f"🏦 Wallet: `{r['direccion']}`",""]
    lines += ["━━━━━━━━━━━━",f"💵 *TOTAL HISTÓRICO DE RETIROS: {money(total)} USDT*"]
    await _send_admin_history(query,'\n'.join(lines),"admin_history_general","Historial General")

def investment_paid_quota_label(row):
    """Devuelve la última cuota realmente acreditada a la inversión.

    Una inversión recién activada después del pago diario no recibió cuota ese día.
    En ese caso la ganancia acumulada sigue en 0 y la cuota debe mostrarse como una
    raya, aunque una versión anterior del bot haya dejado tasa_diaria con un valor
    por defecto. Después de la primera acreditación real, tasa_diaria pasa a contener
    la cuota efectivamente pagada y la mostramos normalmente.
    """
    try:
        accumulated = float(row["ganancia_acumulada"] or 0)
    except Exception:
        accumulated = 0.0
    if accumulated <= 0:
        return "—"
    try:
        paid_rate = float(row["tasa_diaria"] or 0)
    except Exception:
        paid_rate = 0.0
    return quota_label(paid_rate) if paid_rate > 0 else "—"


async def show_admin_investment_history(query, telegram_id):
    user = _user_identity(telegram_id)
    if not user:
        await query.edit_message_text("⚠️ No se encontró ningún usuario con ese ID.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Historial General", callback_data="admin_history_general")]]))
        return
    rows = _history_rows("inversiones", telegram_id, "fecha_inicio ASC, id ASC")
    lines = ["📈 *HISTORIAL COMPLETO DE INVERSIONES*", "", f"👤 Nombre: *{user['nombre'] or '-'}*", f"👤 Usuario: @{user['username'] or '-'}", f"🆔 ID: `{telegram_id}`", "", "📌 *Todas las inversiones registradas, agrupadas por fecha de activación:*", ""]
    total = 0.0
    if not rows:
        lines.append("No hay inversiones registradas.")
    else:
        current_date = None
        for plan, r in enumerate(rows, 1):
            capital = float(r["capital"] or 0); total += capital
            accumulated = float(r["ganancia_acumulada"] or 0)
            target_total = capital * TARGET_MULTIPLIER
            progress_pct = min(200.0, (accumulated / capital * 100) if capital else 0.0)
            date_part, time_part = format_date_time(r["fecha_inicio"])
            if date_part != current_date:
                if current_date is not None: lines.append("")
                lines += [f"📅 *{date_part}*", ""]
                current_date = date_part
            paid_quota = investment_paid_quota_label(r)
            status = str(r["estado"] or "-")
            status_label = "🟢 Activa" if status == "activa" else f"📌 {status.capitalize()}"
            lines += [f"💎 *Plan {plan} — {money(capital)} USDT*", f"🕐 Hora de inicio: *{time_part}*", f"📊 Cuota pagada del día: *{paid_quota}*", f"🎁 Ganancia acumulada: *{money(accumulated)} USDT*", f"📈 Proceso hacia 200%: *{money(accumulated)} / {money(target_total)} USDT* — *{progress_pct:.2f}%*", f"📌 Estado: *{status_label}*", ""]
    lines += ["━━━━━━━━━━━━", f"💰 *CAPITAL HISTÓRICO INVERTIDO: {money(total)} USDT*"]
    await _send_admin_history(query, "\n".join(lines), "admin_history_general", "Historial General")

def get_today_wallet_fund():
    """Devuelve el fondo registrado para la fecha local actual, o None si falta."""
    today = local_today_str()
    conn = db()
    try:
        row = conn.execute(
            "SELECT monto FROM fondos_diarios WHERE fecha = ?",
            (today,)
        ).fetchone()
        if row is None:
            return None
        try:
            amount = float(row["monto"] or 0)
        except (TypeError, ValueError):
            return None
        return amount if math.isfinite(amount) and amount > 0 else None
    finally:
        conn.close()


def local_today_str():
    try:
        tz = ZoneInfo(PROFIT_TIMEZONE)
    except Exception:
        tz = timezone.utc
    return datetime.now(tz).date().isoformat()


def previous_daily_fund():
    """Devuelve el último fondo registrado antes del día local actual."""
    today = local_today_str()
    conn = db()
    try:
        row = conn.execute(
            "SELECT fecha, monto FROM fondos_diarios WHERE fecha < ? ORDER BY fecha DESC LIMIT 1",
            (today,),
        ).fetchone()
        if not row:
            return None
        return {"date": str(row["fecha"]), "amount": float(row["monto"] or 0)}
    finally:
        conn.close()


def sustainability_report(rate_decimal=None):
    """Informe breve: salidas de hoy, reserva diaria/acumulada y meta +15%."""
    today = local_today_str()
    conn = db()
    try:
        fund = conn.execute(
            "SELECT monto, fecha_registro FROM fondos_diarios WHERE fecha=?", (today,)
        ).fetchone()
        if not fund:
            return None
        active = conn.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(capital),0) capital "
            "FROM inversiones WHERE estado='activa'"
        ).fetchone()
        # Cada fecha contribuye una sola vez a la reserva acumulada.
        prior_reserve = conn.execute(
            "SELECT COALESCE(SUM(monto * 0.03), 0) total "
            "FROM fondos_diarios WHERE fecha < ?", (today,)
        ).fetchone()['total']
        pending_wd = conn.execute(
            "SELECT COALESCE(SUM(monto),0) total FROM retiros WHERE estado='pendiente'"
        ).fetchone()['total']
    finally:
        conn.close()

    fund_amount = float(fund['monto'] or 0)
    active_capital = float(active['capital'] or 0)
    rate = float(rate_decimal) if rate_decimal is not None else get_current_quota_decimal()
    reserve_today = fund_amount * 0.03
    quota_base = active_capital + fund_amount - reserve_today
    # Estimación informativa global solicitada: (capital activo + fondo nuevo - reserva) × cuota.
    estimated_quota_total = quota_base * rate
    # Para la sostenibilidad operativa se conserva el cálculo real del mecanismo de crédito:
    # cuota aplicada individualmente al capital de cada inversión activa.
    actual_daily_payments = active_capital * rate
    pending_amount = float(pending_wd or 0)
    total_outgoing = pending_amount + actual_daily_payments
    previous_reserve = float(prior_reserve or 0)
    reserve_accumulated = previous_reserve + reserve_today
    # Las reservas de días anteriores ya se separaron; solo se resta la reserva nueva de hoy.
    # Validación de consistencia: el fondo declarado no puede respaldar menos capital
    # que el total de inversiones activas. Si es inferior, se refleja el déficit
    # frente al capital activo en el neto, en vez de mostrar un saldo positivo engañoso.
    capital_shortfall = max(0.0, active_capital - fund_amount)
    if capital_shortfall > 0.005:
        net_tomorrow = fund_amount - active_capital - total_outgoing - reserve_today
    else:
        net_tomorrow = fund_amount - total_outgoing - reserve_today
    minimum_target = fund_amount * 1.15
    # Si falta respaldo para el capital activo, no se recomienda ninguna cuota.
    funds_for_daily_payments = fund_amount - pending_amount - reserve_today
    if capital_shortfall > 0.005:
        funds_for_daily_payments = -capital_shortfall - pending_amount - reserve_today
    recommended_rate = None
    if active_capital > 0:
        eligible = [r for r in DAILY_QUOTA_OPTIONS if active_capital * (r / 100.0) <= funds_for_daily_payments + 1e-9]
        if eligible:
            recommended_rate = max(eligible) / 100.0
    elif funds_for_daily_payments >= 0:
        recommended_rate = rate

    if rate_decimal is None:
        conn = db()
        try:
            conn.execute(
                "UPDATE fondos_diarios SET saldo_cierre=? WHERE fecha=?",
                (net_tomorrow, today)
            )
            conn.commit()
        finally:
            conn.close()

    if fund_amount <= 0:
        status = '🔴 El fondo declarado debe ser mayor que cero.'
    elif capital_shortfall > 0.005:
        status = (f'🔴 DÉFICIT DE RESPALDO: el fondo declarado es inferior al capital activo '
                  f'en {money(capital_shortfall)} USDT. Revisa el importe introducido.')
    elif net_tomorrow < -0.005:
        status = '⚠️ El fondo no cubre todas las salidas y la reserva del 3%.'
    else:
        status = '🟢 Cálculo actualizado.'
    return {
        'date': today, 'fund': fund_amount, 'active_count': int(active['c'] or 0),
        'active_capital': active_capital, 'quota_base': quota_base, 'pending_wd': pending_amount,
        'rate': rate, 'daily_cost': estimated_quota_total, 'actual_daily_cost': actual_daily_payments,
        'total_outgoing': total_outgoing, 'reserve_minimum': reserve_today,
        'previous_reserve_total': previous_reserve,
        'cumulative_reserve': reserve_accumulated,
        'available_after': fund_amount - total_outgoing,
        'capital_shortfall': capital_shortfall,
        'available_tomorrow': net_tomorrow, 'minimum_target': minimum_target,
        'recommended_rate': recommended_rate, 'status': status,
    }

def sustainability_keyboard(selected_pct=None, selected_amount=None):
    """Muestra solo porcentajes; al seleccionar, previsualiza el importe en verde."""
    buttons = []
    selected_pct = None if selected_pct is None else round(float(selected_pct), 2)
    options = list(DAILY_QUOTA_OPTIONS)
    for start in range(0, len(options), 3):
        row = []
        for pct in options[start:start + 3]:
            selected = selected_pct is not None and round(float(pct), 2) == selected_pct
            label = f"{money(selected_amount or 0)} USDT" if selected else DAILY_QUOTA_LABELS[pct]
            row.append(_inline_button_with_style(
                label, f"sustain_{int(round(pct*100)):02d}", "success" if selected else None
            ))
        buttons.append(row)
    buttons.append([InlineKeyboardButton("✏️ Actualizar fondo de hoy", callback_data="sustain_enter_fund")])
    buttons.append([InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")])
    return InlineKeyboardMarkup(buttons)


async def _restore_sustainability_keyboard(bot, chat_id, message_id, application=None, token=None):
    """Restaura los porcentajes 10 segundos después de la vista previa."""
    await asyncio.sleep(10)
    key = f"{chat_id}:{message_id}"
    active = application.bot_data.setdefault("_sustain_preview_active", {}) if application else {}
    # Si hubo otro toque durante esos 10 segundos, el temporizador más reciente manda.
    if token is not None and active.get(key) != token:
        return
    active.pop(key, None)
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id,
            reply_markup=sustainability_keyboard(),
        )
    except Exception as exc:
        print(f"⚠️ No se pudo restaurar el teclado de sostenibilidad: {exc}")



async def show_sustainability_panel(query, rate_decimal=None):
    report = sustainability_report(rate_decimal)
    previous = previous_daily_fund()
    previous_line = (
        f"📆 Fondo introducido el día anterior ({previous['date']}): *{money(previous['amount'])} USDT*\n\n"
        if previous else "📆 No hay un fondo registrado de un día anterior.\n\n"
    )
    if report is None:
        await query.edit_message_text(
            "📊 *SOSTENIBILIDAD ECONÓMICA*\n\n"
            + previous_line
            + f"⚠️ Falta registrar el fondo real de hoy (*{local_today_str()}*).\n\n"
            "Introduce el total actual de la billetera externa en USDT.\n"
            "Ejemplo: `12500.75`",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✏️ Introducir fondo de hoy", callback_data="sustain_enter_fund")], [InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]])
        )
        return
    rate = report['rate']
    lines = [
        "📊 *SOSTENIBILIDAD ECONÓMICA*",
        f"📅 Fecha: *{report['date']}*",
        (f"📆 Fondo introducido el día anterior ({previous['date']}): *{money(previous['amount'])} USDT*" if previous else "📆 No hay un fondo registrado de un día anterior."),
        f"💼 Total introducido por el administrador: *{money(report['fund'])} USDT*",
        f"📈 Total invertido en planes activos: *{money(report['active_capital'])} USDT*",
        f"🧮 Base estimada de cuotas (capital + fondo − reserva): *{money(report['quota_base'])} USDT*",
    ]
    if report['capital_shortfall'] > 0.005:
        lines.append(f"🚨 *Déficit frente al capital activo: -{money(report['capital_shortfall'])} USDT*")
    lines += [
        f"💵 Total de pagos diarios ({quota_label(rate) if rate else 'cuota sin seleccionar'}): *{money(report['daily_cost'])} USDT*",
        f"📤 Total de retiros pendientes: *{money(report['pending_wd'])} USDT*",
        f"🛡️ Reserva de hoy (3%): *{money(report['reserve_minimum'])} USDT*",
        f"🏦 *Reserva acumulada: {money(report['cumulative_reserve'])} USDT*",
        f"💰 *Neto para operar mañana: {money(report['available_tomorrow'])} USDT*",
        f"🎯 *OBJETIVO MÍNIMO PARA MAÑANA (+15%): {money(report['minimum_target'])} USDT*",
        "",
        report['status'],
    ]
    await query.edit_message_text("\n".join(lines), parse_mode="Markdown", reply_markup=sustainability_keyboard())


async def show_daily_quotas(query):
    current = get_current_quota_decimal()
    # Abrir esta pantalla no depende del registro del fondo de sostenibilidad.
    # El teclado siempre se reconstruye limpio, sin importes ni selecciones anteriores.
    await query.edit_message_text(
        "📊 *CUOTAS DIARIAS*\n\n"
        f"Cuota configurada actualmente: *{quota_label(current) if current else 'Sin seleccionar'}*\n\n"
        "Selecciona una cuota para consultar el importe estimado.\n"
        "Al tocar una cuota, el importe aparecerá en verde durante 10 segundos. "
        "Si vuelves a tocar ese botón verde antes de que desaparezca, podrás confirmar o cancelar la acreditación.\n\n"
        "La acreditación no se ejecuta hasta que pulses Confirmar.",
        parse_mode="Markdown", reply_markup=quota_keyboard())


async def process_quota_callback(query, context, rate_decimal):
    """Primer toque: solo previsualiza importe. Segundo toque verde: pide confirmación."""
    if not is_admin(query.from_user.id):
        await query.answer("⛔ No autorizado.", show_alert=True)
        return
    if rate_decimal not in [round(x/100.0, 6) for x in DAILY_QUOTA_OPTIONS]:
        await query.answer("Cuota no disponible.", show_alert=True)
        return

    due, eligible = _estimated_daily_payout(rate_decimal)
    pct = round(float(rate_decimal) * 100.0, 2)
    code = int(round(float(rate_decimal) * 10000))
    await query.answer(f"Importe estimado: {money(due)} USDT")
    preview_key = f"{query.message.chat_id}:{query.message.message_id}"
    preview_token = str(datetime.now().timestamp())
    context.application.bot_data.setdefault("_quota_preview_active", {})[preview_key] = preview_token
    await query.edit_message_reply_markup(
        reply_markup=quota_keyboard(
            pct, due, selected_callback=f"quota_confirm_preview_{code}"
        )
    )
    if query.message:
        context.application.create_task(
            _restore_daily_quota_keyboard(
                context.bot, query.message.chat_id, query.message.message_id,
                context.application, preview_token
            ),
            name=f"restore-quota-preview-{query.message.chat_id}-{query.message.message_id}",
        )


async def request_quota_confirmation(query, rate_decimal, context=None):
    if not is_admin(query.from_user.id):
        await query.answer("⛔ No autorizado.", show_alert=True)
        return
    due, eligible = _estimated_daily_payout(rate_decimal)
    if context is not None and query.message:
        key = f"{query.message.chat_id}:{query.message.message_id}"
        context.application.bot_data.setdefault("_quota_preview_active", {}).pop(key, None)
    await query.answer()
    await query.edit_message_text(
        "⚠️ *CONFIRMAR ACREDITACIÓN DIARIA*\n\n"
        f"📊 Cuota: *{quota_label(rate_decimal)}*\n"
        f"👥 Inversiones que recibirían acreditación: *{eligible}*\n"
        f"💰 Importe estimado total: *{money(due)} USDT*\n\n"
        "¿Deseas proceder con la acreditación? No se modificará ningún saldo hasta confirmar.",
        parse_mode="Markdown",
        reply_markup=quota_final_confirmation_keyboard(rate_decimal),
    )


async def execute_quota_callback(query, context, rate_decimal):
    if rate_decimal not in [round(x/100.0, 6) for x in DAILY_QUOTA_OPTIONS]:
        await query.answer("Cuota no disponible.", show_alert=True); return
    # Si existe fondo registrado, se conserva la validación del 3% de reserva.
    # Si aún no se registró, la acreditación no queda bloqueada por ese módulo.
    report = sustainability_report(rate_decimal) if get_today_wallet_fund() is not None else None
    if report is not None and float(report["fund"]) <= 0:
        await query.answer("El fondo registrado debe ser mayor que cero.", show_alert=True)
        await show_daily_quotas(query)
        return
    if report is not None and float(report["active_capital"]) > 0 and float(report["available_after"]) < float(report["reserve_minimum"]) - 1e-9:
        recommended = report["recommended_rate"]
        rec_text = quota_label(recommended) if recommended else "ninguna de las cuotas disponibles"
        await query.answer(
            f"Cuota bloqueada: no conserva el 3% de reserva. Cuota máxima recomendada: {rec_text}.",
            show_alert=True
        )
        await show_sustainability_panel(query, rate_decimal)
        return
    processed, total, credited, already, details_or_status = process_daily_quota(rate_decimal)
    if already:
        await query.edit_message_text("⚠️ *PAGO DIARIO YA REALIZADO*\n\nLa acreditación de hoy ya fue ejecutada. No se volverá a pagar una segunda vez el mismo día.", parse_mode="Markdown", reply_markup=back_inline())
        return
    if details_or_status == "weekend_disabled":
        await query.edit_message_text(
            "📅 *ACREDITACIÓN DE FIN DE SEMANA DESACTIVADA*\n\n"
            "Hoy es sábado o domingo y el administrador no ha habilitado la acreditación extraordinaria de fin de semana.",
            parse_mode="Markdown", reply_markup=back_inline()
        )
        return
    details_by_user = details_or_status
    set_current_quota(rate_decimal)
    notified = await send_daily_quota_notifications(context.application, credited, rate_decimal, details_by_user) if credited else 0
    # El respaldo posterior es independiente del respaldo diario programado.
    # Se ejecuta después de completar la acreditación manual.
    await backup_after_accreditation(context.application, "manual")
    await query.edit_message_text(
        "✅ *CUOTA DIARIA APLICADA*\n\n"
        f"📊 Cuota: *{quota_label(rate_decimal)}*\n"
        f"📈 Inversiones acreditadas: *{processed}*\n"
        f"💰 Total acreditado: *{money(total)} USDT*\n"
        f"👥 Usuarios notificados: *{notified}*\n\n"
        "La acreditación fue aplicada sobre el capital de cada inversión activa y limitada al objetivo restante de cada plan.",
        parse_mode="Markdown",
        reply_markup=quota_keyboard())


async def show_daily_payment_info(query, context, rate_decimal=None):
    if get_today_wallet_fund() is None:
        try:
            await query.answer("Por favor, registre primero el monto en Sostenibilidad Económica.", show_alert=True)
        except Exception:
            pass
        await query.edit_message_text(
            "⚠️ *FALTA REGISTRAR EL FONDO DE HOY*\n\n"
            "Por favor, introduzca primero el monto en *Sostenibilidad Económica* para poder consultar los pagos diarios.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📊 Sostenibilidad Económica", callback_data="admin_sustainability")], [InlineKeyboardButton("✏️ Introducir fondo de hoy", callback_data="sustain_enter_fund")], [InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]])
        )
        return
    if rate_decimal is None:
        buttons=[]; row_buttons=[]
        for rate in DAILY_QUOTA_OPTIONS:
            row_buttons.append(InlineKeyboardButton(DAILY_QUOTA_LABELS[rate], callback_data=f"calcquota_{int(round(rate*100)):02d}"))
            if len(row_buttons) == 3:
                buttons.append(row_buttons); row_buttons=[]
        if row_buttons:
            buttons.append(row_buttons)
        buttons.append([InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")])
        context.user_data.pop("admin_payment_info", None)
        await query.edit_message_text(
            "💰 *PAGO DIARIO — CONSULTA*\n\n"
            "Selecciona una de las cuotas disponibles para calcular cuánto correspondería pagar hoy sobre el capital actualmente invertido.\n\n"
            "ℹ️ Esta opción es *solo informativa*: no acredita fondos, no cambia saldos y no envía imágenes.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))
        return
    conn=db(); active_capital=conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]; active=conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]; conn.close()
    due=float(active_capital)*rate_decimal
    await query.edit_message_text(
        "💰 *PAGO DIARIO — CÁLCULO INFORMATIVO*\n\n"
        f"📈 Capital total actualmente invertido: *{money(active_capital)} USDT*\n"
        f"👥 Inversiones activas: *{active}*\n"
        f"📊 Cuota consultada: *{quota_label(rate_decimal)}*\n"
        f"💵 Total que correspondería pagar hoy: *{money(due)} USDT*\n\n"
        "ℹ️ Este cálculo NO acredita fondos, NO cambia saldos y NO envía imágenes.",
        parse_mode="Markdown", reply_markup=back_inline())


# =========================================================
# DEPÓSITOS
# =========================================================

async def start_deposit(update, context):
    if not private_only(update):
        return ConversationHandler.END
    if await maintenance_guard(update):
        return ConversationHandler.END
    if not private_only(update):
        return ConversationHandler.END
    if not is_admin(update.effective_user.id) and not registration_complete(update.effective_user.id):
        await prompt_registration(update, context)
        return ConversationHandler.END
    if not is_admin(update.effective_user.id):
        joined, _, _ = await user_joined_required_channels(context.bot, update.effective_user.id)
        if not joined:
            await send_channel_join_gate(update.effective_chat.id, context, update.effective_user.id)
            return ConversationHandler.END

    context.user_data.clear()
    await update.message.reply_text(
        "💰 *NUEVO DEPÓSITO*\n\n"
        "🟢 *WALLET DE DEPÓSITO*\n"
        f"Red: *TRC20*\n"
        f"`{USDT_TRC20_ADDRESS or 'NO CONFIGURADA'}`\n\n"
        "Envía ahora el monto que vas a depositar en USDT.",
        parse_mode="Markdown"
    )
    return DEP_AMOUNT


async def receive_deposit_amount(update, context):
    if not private_only(update):
        return ConversationHandler.END

    try:
        amount = float(update.message.text.replace(",", ".").strip())
    except ValueError:
        await update.message.reply_text("⚠️ Introduce solamente un número.")
        return DEP_AMOUNT

    if amount <= 0:
        await update.message.reply_text("⚠️ El monto debe ser mayor que 0.")
        return DEP_AMOUNT

    context.user_data["deposit_amount"] = amount

    await update.message.reply_text(
        "🔗 Ahora envía el *hash de la transacción (TXID)*.",
        parse_mode="Markdown"
    )
    return DEP_TX


async def receive_deposit_tx(update, context):
    if not private_only(update):
        return ConversationHandler.END

    tx = update.message.text.strip()

    if len(tx) < 5:
        await update.message.reply_text(
            "⚠️ El TXID parece demasiado corto. Envíalo nuevamente."
        )
        return DEP_TX

    context.user_data["deposit_tx"] = tx

    await update.message.reply_text(
        "📸 Ahora envía una *captura del comprobante* del depósito.\n\n"
        "La captura es obligatoria para registrar el depósito. No se puede omitir.",
        parse_mode="Markdown"
    )
    return DEP_PHOTO


async def remind_deposit_photo_required(update, context):
    if not private_only(update):
        return DEP_PHOTO
    await update.message.reply_text(
        "⚠️ La captura del comprobante es obligatoria para registrar el depósito. "
        "Envía una imagen del comprobante para continuar; no se puede omitir."
    )
    return DEP_PHOTO


async def receive_deposit_photo(update, context):
    if not private_only(update):
        return ConversationHandler.END

    photo = update.message.photo[-1]
    context.user_data["deposit_photo"] = photo.file_id

    return await finish_deposit(update, context)


async def finish_deposit(update, context):
    user_id = update.effective_user.id
    amount = float(context.user_data.get("deposit_amount", 0))
    plan_amount = float(context.user_data.get("deposit_plan_amount", 0) or 0)
    tx = context.user_data.get("deposit_tx", "")
    photo_id = context.user_data.get("deposit_photo", "")

    conn = db()
    cur = conn.execute("""
        INSERT INTO depositos (
            telegram_id, monto, tx_hash, foto_file_id,
            estado, fecha, plan_monto
        )
        VALUES (?, ?, ?, ?, 'pendiente', ?, ?)
    """, (
        user_id,
        amount,
        tx,
        photo_id,
        now_iso(),
        plan_amount
    ))
    deposit_id = cur.lastrowid
    conn.commit()
    conn.close()

    add_movement(
        user_id,
        "deposito_pendiente",
        amount,
        "Nuevo depósito enviado para revisión"
    )

    await update.message.reply_text(
        "⏳ *DEPÓSITO ENVIADO*\n\n"
        f"Monto: *{money(amount)} USDT*\n"
        f"TXID: `{tx}`\n\n"
        "El administrador revisará el depósito manualmente.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔎 Ver TXID en TRONSCAN", url=tx_explorer_url(tx))]])
    )

    admin_text = (
        "📥 *NUEVA SOLICITUD DE DEPÓSITO*\n\n"
        f"Usuario: `{user_id}`\n"
        f"Nombre: {update.effective_user.full_name}\n"
        f"Monto: *{money(amount)} USDT*\n"
        f"TXID: `{tx}`"
    )

    admin_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔎 Ver TXID en TRONSCAN", url=tx_explorer_url(tx))],
        [
            InlineKeyboardButton(
                "✅ Aprobar",
                callback_data=f"dep_approve_{deposit_id}"
            ),
            InlineKeyboardButton(
                "❌ Rechazar",
                callback_data=f"dep_reject_{deposit_id}"
            )
        ]
    ])

    try:
        await context.bot.send_message(
            chat_id=ADMIN_TELEGRAM_ID,
            text=admin_text,
            parse_mode="Markdown",
            reply_markup=admin_keyboard
        )

        if photo_id:
            await context.bot.send_photo(
                chat_id=ADMIN_TELEGRAM_ID,
                photo=photo_id,
                caption="📸 Comprobante del depósito"
            )
    except Exception as e:
        print(f"Error notificando depósito al admin: {e}")

    context.user_data.clear()
    return ConversationHandler.END


async def cancel_deposit(update, context):
    context.user_data.clear()
    await update.message.reply_text("❌ Depósito cancelado.")
    return ConversationHandler.END


# =========================================================
# RETIROS
# =========================================================

async def show_withdraw_confirmation(update, context, amount):
    fee = round(amount * WITHDRAWAL_FEE_RATE, 2)
    net = round(amount - fee, 2)
    context.user_data["withdraw_amount"] = amount
    context.user_data["withdraw_fee"] = fee
    context.user_data["withdraw_net"] = net
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar retiro", callback_data="withdraw_confirm")],
        [InlineKeyboardButton("❌ Cancelar", callback_data="withdraw_cancel")]
    ])
    await update.message.reply_text(
        "💸 *RESUMEN DEL RETIRO*\n\n"
        f"💰 Monto solicitado: *{money(amount)} USDT*\n"
        f"📉 Comisión de retiro (3%): *{money(fee)} USDT*\n"
        f"💵 Neto que recibirás: *{money(net)} USDT*\n\n"
        "La comisión del 3% se descuenta del monto que solicitas. "
        "Revisa los valores antes de confirmar.",
        parse_mode="Markdown", reply_markup=keyboard
    )


async def start_withdraw(update, context):
    if not private_only(update):
        return ConversationHandler.END
    if await maintenance_guard(update):
        return ConversationHandler.END
    if not private_only(update):
        return ConversationHandler.END
    if not is_admin(update.effective_user.id) and not registration_complete(update.effective_user.id):
        await prompt_registration(update, context)
        return ConversationHandler.END
    if not is_admin(update.effective_user.id):
        joined, _, _ = await user_joined_required_channels(context.bot, update.effective_user.id)
        if not joined:
            await send_channel_join_gate(update.effective_chat.id, context, update.effective_user.id)
            return ConversationHandler.END

    row = get_user(update.effective_user.id)
    balance = float(row["saldo"]) if row else 0

    await update.message.reply_text(
        "💸 *SOLICITAR RETIRO*\n\n"
        f"Saldo disponible: *{money(balance)} USDT*\n"
        f"Mínimo: *{money(MIN_WITHDRAWAL)} USDT*\n"
        "Frecuencia: *1 retiro cada 7 días*\n"
        "Comisión: *3%* sobre el monto solicitado\n"
        f"Wallet registrada: `{row['wallet_retiro'] if row and row['wallet_retiro'] else 'No registrada'}`\n\n"
        "Introduce el monto que deseas retirar. Al indicar el monto, el bot calculará la comisión y el neto que recibirás.",
        parse_mode="Markdown"
    )

    context.user_data.clear()
    return WITHDRAW_AMOUNT


async def receive_withdraw_amount(update, context):
    if not private_only(update):
        return ConversationHandler.END

    try:
        amount = float(update.message.text.replace(",", ".").strip())
    except ValueError:
        await update.message.reply_text("⚠️ Introduce un monto válido.")
        return WITHDRAW_AMOUNT

    if amount < MIN_WITHDRAWAL:
        await update.message.reply_text(
            f"⚠️ El retiro mínimo es de *{money(MIN_WITHDRAWAL)} USDT*.",
            parse_mode="Markdown"
        )
        return WITHDRAW_AMOUNT

    can_withdraw, remaining = withdrawal_wait_info(update.effective_user.id)
    if not can_withdraw:
        await update.message.reply_text(
            "⏳ *RETIRO SEMANAL*\n\n"
            f"Ya realizaste una solicitud de retiro.\n"
            f"Podrás solicitar otro retiro en aproximadamente *{withdrawal_wait_text(remaining)}*.",
            parse_mode="Markdown"
        )
        return WITHDRAW_AMOUNT

    balance = user_balance(update.effective_user.id)

    row = get_user(update.effective_user.id)
    gains_available = float(row["ganancias_disponibles"] or 0) if row else 0.0
    if amount > gains_available:
        await update.message.reply_text(
            f"⚠️ Solo puedes retirar ganancias disponibles.\nDisponible para retirar: {money(gains_available)} USDT"
        )
        return WITHDRAW_AMOUNT

    context.user_data["withdraw_amount"] = amount
    row = get_user(update.effective_user.id)
    registered_wallet = (row["wallet_retiro"] or "").strip() if row else ""
    if registered_wallet:
        await show_withdraw_confirmation(update, context, amount)
        return WITHDRAW_AMOUNT
    await update.message.reply_text("📍 Envía ahora tu dirección *USDT TRC20*.", parse_mode="Markdown")
    return WITHDRAW_ADDRESS


async def receive_withdraw_address(update, context):
    if not private_only(update):
        return ConversationHandler.END

    address = update.message.text.strip()
    amount = float(context.user_data.get("withdraw_amount", 0))
    user_id = update.effective_user.id

    if amount < MIN_WITHDRAWAL:
        await update.message.reply_text(f"⚠️ El retiro mínimo es de *{money(MIN_WITHDRAWAL)} USDT*.", parse_mode="Markdown")
        return WITHDRAW_AMOUNT

    can_withdraw, remaining = withdrawal_wait_info(user_id)
    if not can_withdraw:
        await update.message.reply_text(
            "⏳ *RETIRO SEMANAL*\n\n"
            f"Ya realizaste una solicitud de retiro.\nPodrás solicitar otro en aproximadamente *{withdrawal_wait_text(remaining)}*.",
            parse_mode="Markdown"
        )
        return ConversationHandler.END

    if len(address) < 20:
        await update.message.reply_text(
            "⚠️ La dirección parece inválida. Envíala nuevamente."
        )
        return WITHDRAW_ADDRESS

    conn = db()

    row = conn.execute(
        "SELECT saldo FROM usuarios WHERE telegram_id = ?",
        (user_id,)
    ).fetchone()

    if not row or float(row["saldo"]) < amount:
        conn.close()
        await update.message.reply_text(
            "⚠️ El saldo ya no es suficiente para esta solicitud."
        )
        return ConversationHandler.END

    conn.execute("""
        UPDATE usuarios
        SET saldo = saldo - ?, ganancias_disponibles = ganancias_disponibles - ?
        WHERE telegram_id = ?
    """, (amount, amount, user_id))

    cur = conn.execute("""
        INSERT INTO retiros (
            telegram_id, monto, direccion, estado, fecha
        )
        VALUES (?, ?, ?, 'pendiente', ?)
    """, (
        user_id,
        amount,
        address,
        now_iso()
    ))

    withdrawal_id = cur.lastrowid
    conn.commit()
    conn.close()

    add_movement(
        user_id,
        "retiro_pendiente",
        amount,
        f"Retiro #{withdrawal_id} enviado para revisión"
    )

    await update.message.reply_text(
        "⏳ *RETIRO SOLICITADO*\n\n"
        f"ID: `{withdrawal_id}`\n"
        f"Monto: *{money(amount)} USDT*\n"
        f"Red: *TRC20*\n"
        f"Dirección: `{address}`\n\n"
        "El administrador revisará y procesará la solicitud.",
        parse_mode="Markdown"
    )

    withdrawal_buttons = []
    if admin_wallet_url():
        withdrawal_buttons.append([InlineKeyboardButton("💼 Abrir mi wallet", url=admin_wallet_url())])
    withdrawal_buttons.append([
        InlineKeyboardButton("✅ Aprobar", callback_data=f"wd_approve_{withdrawal_id}"),
        InlineKeyboardButton("❌ Rechazar", callback_data=f"wd_reject_{withdrawal_id}")
    ])
    keyboard = InlineKeyboardMarkup(withdrawal_buttons)

    try:
        await context.bot.send_message(
            chat_id=ADMIN_TELEGRAM_ID,
            text=(
                "📤 *NUEVO RETIRO PENDIENTE*\n\n"
                f"ID: `{user_id}`\n"
                f"Usuario: @{(update.effective_user.username or '-').lstrip('@')}\n"
                f"Monto solicitado: *{money(amount)} USDT*\n"
                f"📉 Comisión de retiro (3%): *{money(round(amount * WITHDRAWAL_FEE_RATE, 2))} USDT*\n"
                f"💵 Neto a enviar al usuario: *{money(round(amount - round(amount * WITHDRAWAL_FEE_RATE, 2), 2))} USDT*\n"
                f"Dirección TRC20:\n`{address}`"
            ),
            parse_mode="Markdown",
            reply_markup=keyboard
        )
    except Exception as e:
        print(f"Error notificando retiro al admin: {e}")

    context.user_data.clear()
    return ConversationHandler.END


async def cancel_withdraw(update, context):
    context.user_data.clear()
    await update.message.reply_text("❌ Retiro cancelado.")
    return ConversationHandler.END


# =========================================================
# HISTORIAL
# =========================================================

def _history_rows(table, telegram_id, order="id ASC"):
    allowed = {"depositos", "retiros", "inversiones"}
    if table not in allowed:
        raise ValueError("Tabla de historial no permitida")
    conn = db()
    rows = conn.execute(f"SELECT * FROM {table} WHERE telegram_id=? ORDER BY {order}", (telegram_id,)).fetchall()
    conn.close()
    return rows


def _user_identity(telegram_id):
    conn = db()
    row = conn.execute("SELECT nombre,username FROM usuarios WHERE telegram_id=?", (telegram_id,)).fetchone()
    conn.close()
    return row


async def show_history(query):
    """Menú de consultas históricas del usuario."""
    await query.edit_message_text(
        "📜 *HISTORIAL*\n\n"
        "Selecciona exactamente qué información deseas consultar:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📊 Ganancias Diarias", callback_data="user_history_gains")],
            [InlineKeyboardButton("🎁 Ganancias por Referidos", callback_data="user_history_referrals")],
            [InlineKeyboardButton("📥 Depósitos", callback_data="user_history_deposits")],
            [InlineKeyboardButton("📤 Retiros", callback_data="user_history_withdrawals")],
            [InlineKeyboardButton("📈 Inversiones", callback_data="user_history_investments")],
            [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")],
        ])
    )


def _split_history_markdown(text, max_chars=3800):
    """Divide un historial respetando líneas completas para no romper Markdown.

    El fallo que podía aparecer después de una reinversión ocurría cuando el
    historial crecía lo suficiente para superar el límite de un mensaje y el
    corte por caracteres partía una marca Markdown (por ejemplo *texto* o
    `código`). Telegram rechazaba entonces el mensaje completo.
    """
    lines = text.splitlines()
    chunks = []
    current = []
    current_len = 0

    for line in lines:
        # +1 por el salto de línea entre líneas.
        line_len = len(line) + (1 if current else 0)

        # Si una línea aislada supera el límite, la dividimos sin perderla.
        if len(line) > max_chars:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_len = 0
            for start in range(0, len(line), max_chars):
                chunks.append(line[start:start + max_chars])
            continue

        if current and current_len + line_len > max_chars:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += line_len

    if current:
        chunks.append("\n".join(current))

    return chunks or [text]


async def _send_user_history(query, text, back_callback="user_history"):
    """Envía el historial completo sin romper el Markdown al superar 4096 caracteres."""
    chunks = _split_history_markdown(text, 3800)
    await query.edit_message_text(
        chunks[0],
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⬅️ Historial", callback_data=back_callback)],
            [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")],
        ])
    )
    for extra in chunks[1:]:
        await query.message.reply_text(extra, parse_mode="Markdown")


async def show_user_daily_gains(query):
    """Muestra ganancias históricas por fecha y por Plan, en orden cronológico."""
    user_id = query.from_user.id
    conn = db()
    rows = conn.execute(
        "SELECT id,fecha,monto,descripcion FROM movimientos "
        "WHERE telegram_id=? AND tipo='ganancia' ORDER BY fecha ASC, id ASC",
        (user_id,)
    ).fetchall()
    investments = {
        int(r["id"]): r for r in conn.execute(
            "SELECT id,capital FROM inversiones WHERE telegram_id=?", (user_id,)
        ).fetchall()
    }
    plan_numbers = {}
    for idx, r in enumerate(conn.execute(
        "SELECT id FROM inversiones WHERE telegram_id=? ORDER BY id ASC", (user_id,)
    ).fetchall(), 1):
        plan_numbers[int(r["id"])] = idx
    conn.close()

    lines = ["📊 *HISTORIAL DE GANANCIAS DIARIAS*", "",
             "📌 Detalle de cada acreditación por fecha y por plan:", ""]
    if not rows:
        lines.append("No tienes ganancias diarias acreditadas todavía.")
        await _send_user_history(query, "\n".join(lines))
        return

    grouped, by_day = [], {}
    for r in rows:
        raw_date = str(r["fecha"])
        try:
            dt = datetime.fromisoformat(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            local_dt = dt.astimezone(ZoneInfo(PROFIT_TIMEZONE))
            day_key = local_dt.date().isoformat()
            day_label = local_dt.strftime("%d-%m-%y")
            time_label = local_dt.strftime("%H:%M:%S")
        except Exception:
            day_key = raw_date[:10]
            day_label = raw_date[:10]
            time_label = raw_date[11:19] if len(raw_date) >= 19 else "-"
        item = by_day.get(day_key)
        if item is None:
            item = {"day": day_label, "time": time_label, "items": [], "total": 0.0}
            by_day[day_key] = item
            grouped.append(item)
        amount = float(r["monto"] or 0)
        quota = _quota_from_movement_description(r["descripcion"])
        match = re.search(r"inversi[oó]n\s+#(\d+)", r["descripcion"] or "", re.IGNORECASE)
        investment_id = int(match.group(1)) if match else None
        inv = investments.get(investment_id) if investment_id is not None else None
        plan_number = plan_numbers.get(investment_id) if inv else None
        capital = float(inv["capital"] or 0) if inv else 0.0
        item["total"] += amount
        item["items"].append({"plan_number": plan_number, "capital": capital, "quota": quota, "amount": amount})

    grand_total = 0.0
    for item in grouped:
        grand_total += item["total"]
        lines.append(f"📅 *{item['day']}*")
        lines.append(f"🕐 *Hora: {item['time']}*")
        lines.append("")
        for detail in item["items"]:
            plan_text = (
                f"Plan {detail['plan_number']} de {money(detail['capital'])} USDT"
                if detail["plan_number"] is not None else "Plan no identificado"
            )
            quota_text = f"{detail['quota']*100:.2f}%" if detail["quota"] else "No registrada"
            lines.append(f"🔹 *{plan_text} — cuota {quota_text} — ganancias {money(detail['amount'])} USDT*")
        lines += ["", "━━━━━━━━━━━━", f"💵 *TOTAL DEL DÍA: {money(item['total'])} USDT*", ""]
    lines += ["━━━━━━━━━━━━", f"💰 *TOTAL HISTÓRICO DE GANANCIAS: {money(grand_total)} USDT*"]
    await _send_user_history(query, "\n".join(lines))


async def show_user_referral_bonus_history(query):
    """Muestra al usuario sus bonos directos e indirectos, con detalle y totales."""
    user_id = query.from_user.id
    conn = db()
    rows = conn.execute(
        "SELECT id, fecha, tipo, monto, descripcion FROM movimientos "
        "WHERE telegram_id=? AND tipo IN ('bono_referido', 'bono_referido_multinivel') "
        "ORDER BY fecha ASC, id ASC",
        (user_id,)
    ).fetchall()
    conn.close()

    direct_total = 0.0
    indirect_total = 0.0
    lines = [
        "🎁 *HISTORIAL DE GANANCIAS POR REFERIDOS*", "",
        "Aquí puedes consultar los bonos directos e indirectos que se te han acreditado.", ""
    ]

    if not rows:
        lines.extend([
            "Todavía no tienes bonos por referidos acreditados.", "",
            "━━━━━━━━━━━━",
            "🤝 Bonos directos: *0.00 USDT*",
            "🌐 Bonos indirectos: *0.00 USDT*",
            "💰 *TOTAL DE BONOS: 0.00 USDT*"
        ])
        await _send_user_history(query, "\\n".join(lines))
        return

    for row in rows:
        amount = float(row["monto"] or 0)
        is_indirect = row["tipo"] == "bono_referido_multinivel"
        if is_indirect:
            indirect_total += amount
            kind = "🌐 Bono indirecto"
        else:
            direct_total += amount
            kind = "🤝 Bono directo"

        date_label, time_label = format_date_time(row["fecha"])
        lines.extend([
            f"{kind}: *{money(amount)} USDT*",
            f"📅 Fecha: *{date_label}*",
            f"🕐 Hora: *{time_label}*"
        ])
        if row["descripcion"]:
            lines.append(f"📌 Detalle: {row['descripcion']}")
        lines.append("")

    lines.extend([
        "━━━━━━━━━━━━",
        f"🤝 *TOTAL BONOS DIRECTOS: {money(direct_total)} USDT*",
        f"🌐 *TOTAL BONOS INDIRECTOS: {money(indirect_total)} USDT*",
        f"💰 *TOTAL DE BONOS POR REFERIDOS: {money(direct_total + indirect_total)} USDT*"
    ])
    await _send_user_history(query, "\\n".join(lines))


async def show_user_deposit_history(query):
    user_id = query.from_user.id
    rows = _history_rows("depositos", user_id, "fecha ASC, id ASC")
    lines = ["📥 *HISTORIAL COMPLETO DE DEPÓSITOS*", "", "📌 Todos tus depósitos registrados, desde el primero hasta el último:", ""]
    total = 0.0
    if not rows:
        lines.append("No tienes depósitos registrados.")
    else:
        for idx, r in enumerate(rows, 1):
            amount = float(r["monto"] or 0)
            total += amount
            lines += [
                "📥 *Depósito*",
                f"📅 Fecha: *{format_date_time(r['fecha'])[0]}*", f"🕐 Hora: *{format_date_time(r['fecha'])[1]}*",
                f"💰 Monto: *{money(amount)} USDT*",
                f"📌 Estado: *{r['estado']}*",
            ]
            if r["tx_hash"]:
                lines.append(f"🔗 TX: `{r['tx_hash']}`")
            lines.append("")
        lines += ["━━━━━━━━━━━━", f"💵 *TOTAL HISTÓRICO DE DEPÓSITOS: {money(total)} USDT*"]
    await _send_user_history(query, "\n".join(lines))


async def show_user_withdraw_history(query):
    user_id = query.from_user.id
    rows = _history_rows("retiros", user_id, "fecha ASC, id ASC")
    lines = ["📤 *HISTORIAL COMPLETO DE RETIROS*", "", "📌 Todos tus retiros registrados, desde el primero hasta el último:", ""]
    total = 0.0
    if not rows:
        lines.append("No tienes retiros registrados.")
    else:
        for idx, r in enumerate(rows, 1):
            amount = float(r["monto"] or 0)
            fee = round(amount * WITHDRAWAL_FEE_RATE, 2)
            net = round(amount - fee, 2)
            total += amount
            lines += [
                "📤 *Retiro*",
                f"📅 Fecha: *{format_date_time(r['fecha'])[0]}*", f"🕐 Hora: *{format_date_time(r['fecha'])[1]}*",
                f"💰 Monto solicitado: *{money(amount)} USDT*",
                f"📉 Comisión (3%): *{money(fee)} USDT*",
                f"💵 Neto a recibir: *{money(net)} USDT*",
                f"📌 Estado: *{r['estado']}*",
                f"🏦 Wallet TRC20: `{r['direccion']}`",
                "",
            ]
        lines += ["━━━━━━━━━━━━", f"💵 *TOTAL HISTÓRICO DE RETIROS: {money(total)} USDT*"]
    await _send_user_history(query, "\n".join(lines))


async def show_user_investment_history(query):
    """Historial completo de inversiones agrupado por fecha de activación.

    Usa únicamente columnas explícitas de la tabla para que una inversión nueva
    creada por reinversión no pueda romper toda la consulta histórica.
    """
    user_id = query.from_user.id
    try:
        conn = db()
        rows = conn.execute(
            "SELECT id, capital, ganancia_acumulada, tasa_diaria, estado, fecha_inicio "
            "FROM inversiones WHERE telegram_id=? ORDER BY fecha_inicio ASC, id ASC",
            (user_id,)
        ).fetchall()
        total_deposited = conn.execute(
            "SELECT COALESCE(SUM(monto),0) AS s FROM depositos WHERE telegram_id=? AND estado='aprobado'",
            (user_id,)
        ).fetchone()["s"]
        active_invested = conn.execute(
            "SELECT COALESCE(SUM(capital),0) AS s FROM inversiones WHERE telegram_id=? AND estado='activa'",
            (user_id,)
        ).fetchone()["s"]
        total_gains = conn.execute(
            "SELECT COALESCE(SUM(ganancia_acumulada),0) AS s FROM inversiones WHERE telegram_id=?",
            (user_id,)
        ).fetchone()["s"]
        balance_row = conn.execute(
            "SELECT saldo FROM usuarios WHERE telegram_id=?", (user_id,)
        ).fetchone()
        conn.close()

        balance = float(balance_row["saldo"] or 0) if balance_row else 0.0
        lines = [
            "📈 *HISTORIAL COMPLETO DE INVERSIONES*",
            "",
            "📌 Todas tus inversiones, desde Plan 1 hasta la última, agrupadas por fecha de activación:",
            ""
        ]

        if not rows:
            lines.append("No tienes inversiones registradas.")
        else:
            current_date = None
            for plan_number, r in enumerate(rows, 1):
                capital = float(r["capital"] or 0)
                accumulated = float(r["ganancia_acumulada"] or 0)
                target_total = capital * TARGET_MULTIPLIER
                date_part, time_part = format_date_time(r["fecha_inicio"])

                if date_part != current_date:
                    if current_date is not None:
                        lines.append("")
                    lines += [f"📅 *{date_part}*", ""]
                    current_date = date_part

                status = str(r["estado"] or "-")
                status_label = "🟢 Activa" if status == "activa" else f"📌 {status.capitalize()}"

                # Una inversión recién creada por reinversión tiene 0 de ganancia
                # y todavía no recibió cuota: se muestra una raya.
                if accumulated <= 0:
                    paid_quota = "—"
                else:
                    try:
                        paid_rate = float(r["tasa_diaria"] or 0)
                    except Exception:
                        paid_rate = 0.0
                    paid_quota = quota_label(paid_rate) if paid_rate > 0 else "—"

                progress_pct = min(100.0, (accumulated / capital * 100) if capital else 0.0)
                lines += [
                    f"💰 *Plan {plan_number} — {money(capital)} USDT*",
                    f"🕐 Hora de inicio: *{time_part}*",
                    f"📊 Cuota pagada del día: *{paid_quota}*",
                    f"🎁 Ganancias acumuladas: *{money(accumulated)} USDT*",
                    f"📈 Proceso hacia 200%: *{money(accumulated)} / {money(target_total)} USDT* — *{progress_pct:.2f}%*",
                    f"📌 Estado: *{status_label}*",
                    ""
                ]

        lines += [
            "━━━━━━━━━━━━",
            "📊 *RESUMEN DE LA CUENTA*",
            "",
            f"💰 Total depositado aprobado: *{money(total_deposited)} USDT*",
            f"💳 Saldo disponible: *{money(balance)} USDT*",
            f"📊 Capital actualmente invertido: *{money(active_invested)} USDT*",
            f"💵 Ganancia acumulada: *{money(total_gains)} USDT*",
            "📅 Rendimiento diario: *variable* según la cuota seleccionada por el administrador."
        ]
        await _send_user_history(query, "\n".join(lines))

    except Exception as e:
        print(f"❌ Error cargando historial de inversiones del usuario {user_id}: {type(e).__name__}: {e}")
        try:
            await query.edit_message_text(
                "⚠️ *No se pudo cargar el historial de inversiones.*\n\n"
                "La inversión puede seguir activa. Puedes comprobarla desde *📈 Ver inversiones*.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📈 Ver inversiones", callback_data="user_invest")],
                    [InlineKeyboardButton("⬅️ Historial", callback_data="user_history")],
                    [InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
                ])
            )
        except Exception as fallback_error:
            print(f"❌ Error mostrando fallback del historial de inversiones: {fallback_error}")

# =========================================================
# CALLBACKS
# =========================================================

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.message is None:
        return

    # TODO EL PANEL PRIVADO
    if query.message.chat.type != ChatType.PRIVATE:
        await query.answer(
            "Este menú solo funciona en el chat privado con el bot.",
            show_alert=True
        )
        return

    user_id = query.from_user.id
    if not is_admin(user_id):
        conn = db()
        conn.execute("UPDATE usuarios SET last_activity=? WHERE telegram_id=?", (now_iso(), user_id))
        conn.commit(); conn.close()
    data = query.data or ""

    if data == "monthly_quotas":
        await send_monthly_quotas(query.message, user_id)
        return
    if data == "monthly_noop":
        return
    if data.startswith("monthly_month_"):
        monthly_state_key = f"{query.message.chat_id}:{query.message.message_id}"
        context.application.bot_data.setdefault("_monthly_preview_active", {}).pop(monthly_state_key, None)
        context.application.bot_data.setdefault("_monthly_day_selection", {}).pop(monthly_state_key, None)
        context.application.bot_data.setdefault("_monthly_amount_day", {}).pop(monthly_state_key, None)
        try:
            month_key = data.rsplit("_", 1)[1]
            year, month = int(month_key[:4]), int(month_key[4:6])
        except (ValueError, IndexError):
            await query.answer("Mes inválido.", show_alert=True)
            return
        await show_monthly_calendar(query, user_id, year, month)
        return
    if data.startswith("monthly_info_"):
        date_key = data.replace("monthly_info_", "", 1)
        try:
            date_value = datetime.strptime(date_key, "%Y%m%d")
        except ValueError:
            await query.answer("Fecha inválida.", show_alert=True)
            return
        months = _monthly_rows_by_month()
        month_key = date_value.strftime("%Y%m")
        month_data = months.get(month_key)
        if not month_data or date_value.day not in month_data["days"]:
            await query.answer("No hay un pago registrado para ese día.", show_alert=True)
            return

        # Dos fases independientes, cada una visible durante 10 segundos:
        # 1) primer clic: solo porcentaje, botón verde;
        # 2) segundo clic en el mismo día: solo importe, otro color.
        monthly_state_key = f"{query.message.chat_id}:{query.message.message_id}"
        states = context.application.bot_data.setdefault("_monthly_day_selection", {})
        previews = context.application.bot_data.setdefault("_monthly_preview_active", {})
        selected = states.get(monthly_state_key)
        show_amount = selected == date_key
        if show_amount:
            detail_day = date_value.day
            highlighted_day = None
            states.pop(monthly_state_key, None)
            context.application.bot_data.setdefault("_monthly_amount_day", {})[monthly_state_key] = date_key
            await query.answer("Importe de la cuota pagada.")
        else:
            context.application.bot_data.setdefault("_monthly_amount_day", {}).pop(monthly_state_key, None)
            states[monthly_state_key] = date_key
            highlighted_day = date_value.day
            detail_day = None
            pct_text = f"{float(month_data['days'][date_value.day]['pct']):.2f}".replace(".", ",")
            await query.answer(f"Cuota pagada: {pct_text}%")

        # Cada fase inicia su propio plazo de 10 segundos. Un clic posterior
        # invalida el temporizador anterior para que no restaure antes de tiempo.
        preview_token = uuid.uuid4().hex
        previews[monthly_state_key] = preview_token
        await query.edit_message_reply_markup(
            reply_markup=_monthly_calendar_markup(
                month_key, month_data, sorted(months.keys()), user_id,
                highlighted_day=highlighted_day, detail_day=detail_day,
            )
        )
        context.application.create_task(
            _restore_monthly_day_button(
                context.application.bot, query.message.chat_id,
                query.message.message_id, month_key, user_id,
                application=context.application, token=preview_token,
            )
        )
        if show_amount:
            amount_label = f"{money(month_data['days'][date_value.day]['total'])} USDT"
            context.application.create_task(
                _scroll_monthly_amount_button(
                    context.application.bot, query.message.chat_id,
                    query.message.message_id, month_key, user_id,
                    amount_label, context.application, preview_token,
                )
            )
        return

    # La guía y el botón de registro deben funcionar antes de completar el registro,
    # especialmente para usuarios nuevos que llegaron mediante un referido.
    if data == "user_guide":
        await send_user_guide(user_id, context, registration_button=False)
        return

    if data == "start_registration":
        context.user_data.clear()
        await prompt_registration(query.message, context, user=query.from_user)
        return

    if data == "verify_channels":
        await verify_channels_callback(query, context)
        return

    if not is_admin(user_id) and is_maintenance():
        await query.answer("🔧 Bot en mantenimiento. Intenta más tarde.", show_alert=True)
        return
    if not is_admin(user_id) and not registration_complete(user_id):
        await query.answer("📝 Primero debes completar tu registro.", show_alert=True)
        await prompt_registration(query.message, context, user=query.from_user)
        return
    if not is_admin(user_id):
        joined, _, _ = await user_joined_required_channels(context.bot, user_id)
        if not joined:
            await send_channel_join_gate(user_id, context, user_id, edit_message=query)
            return

    print(
        f"[CALLBACK] user_id={user_id} "
        f"chat_id={query.message.chat.id} data={data}"
    )

    # -----------------------------------------------------
    # FLUJOS ADMINISTRATIVOS DE RETIROS
    # -----------------------------------------------------
    if is_admin(user_id) and data.startswith("wd_approve_"):
        wid=int(data.rsplit("_",1)[1]); conn=db(); row=conn.execute("SELECT * FROM retiros WHERE id=? AND estado='pendiente'",(wid,)).fetchone(); conn.close()
        if not row: await query.answer("Este retiro ya fue procesado.",show_alert=True); return
        context.user_data["withdraw_admin_action"]="approve"; context.user_data["withdraw_admin_id"]=wid
        await query.edit_message_text(f"✅ *APROBAR RETIRO #{wid}*\n\nEscribe primero el mensaje que deseas enviar al usuario. Después te pediré la captura del comprobante.",parse_mode="Markdown")
        return
    if is_admin(user_id) and data.startswith("wd_reject_"):
        wid=int(data.rsplit("_",1)[1]); conn=db(); row=conn.execute("SELECT * FROM retiros WHERE id=? AND estado='pendiente'",(wid,)).fetchone(); conn.close()
        if not row: await query.answer("Este retiro ya fue procesado.",show_alert=True); return
        context.user_data["withdraw_admin_action"]="reject"; context.user_data["withdraw_admin_id"]=wid
        await query.edit_message_text(f"❌ *RECHAZAR RETIRO #{wid}*\n\nEscribe ahora el motivo del rechazo que se enviará al usuario.",parse_mode="Markdown")
        return

    # -----------------------------------------------------
    # SOPORTE ADMIN
    # -----------------------------------------------------
    if data.startswith("support_reply_"):
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        try:
            target=int(data.rsplit("_",1)[1])
        except ValueError:
            await query.answer("Usuario inválido.", show_alert=True); return
        context.user_data["support_reply_user_id"] = target
        await query.edit_message_text("💬 *RESPONDER SOPORTE*\n\nEscribe ahora la respuesta que deseas enviar al usuario.\n\nLa respuesta llegará únicamente a ese usuario.",parse_mode="Markdown")
        return

    # -----------------------------------------------------
    # HISTORIAL GENERAL ADMIN
    # -----------------------------------------------------
    if data == "admin_history_general":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        for key in ("await_admin_daily_user_id", "await_admin_ref_direct_user_id", "await_admin_ref_indirect_user_id", "await_admin_deposit_user_id", "await_admin_withdraw_user_id", "await_admin_invest_user_id"):
            context.user_data.pop(key, None)
        await show_admin_history_menu(query)
        return

    admin_history_prompts = {
        "admin_history_daily": ("await_admin_daily_user_id", "📊 *CONSULTAR GANANCIAS DIARIAS POR ID*"),
        "admin_history_ref_direct": ("await_admin_ref_direct_user_id", "🎁 *CONSULTAR GANANCIAS POR REFERIDOS DIRECTOS POR ID*"),
        "admin_history_ref_indirect": ("await_admin_ref_indirect_user_id", "🌐 *CONSULTAR GANANCIAS POR REFERIDOS INDIRECTOS POR ID*"),
        "admin_history_deposits": ("await_admin_deposit_user_id", "📥 *CONSULTAR DEPÓSITOS POR ID*"),
        "admin_history_withdrawals": ("await_admin_withdraw_user_id", "📤 *CONSULTAR RETIROS POR ID*"),
        "admin_history_investments": ("await_admin_invest_user_id", "📈 *CONSULTAR INVERSIONES POR ID*"),
    }
    if data in admin_history_prompts:
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        flag, title = admin_history_prompts[data]
        for key in ("await_admin_daily_user_id", "await_admin_ref_direct_user_id", "await_admin_ref_indirect_user_id", "await_admin_deposit_user_id", "await_admin_withdraw_user_id", "await_admin_invest_user_id"):
            context.user_data.pop(key, None)
        context.user_data[flag] = True
        await query.edit_message_text(
            f"{title}\n\nEscribe el ID de Telegram del usuario que quieres consultar.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="admin_history_general")]])
        )
        return

    # -----------------------------------------------------
    # ADMIN
    # -----------------------------------------------------

    if (data.startswith("admin_") or data.startswith("dep_approve_") or
            data.startswith("dep_reject_") or data.startswith("wd_approve_") or
            data.startswith("wd_reject_")):
        if not is_admin(user_id):
            await query.answer(
                "⛔ No autorizado.",
                show_alert=True
            )
            return

    if data == "admin_users":
        conn = db()
        count = conn.execute("SELECT COUNT(*) AS c FROM usuarios").fetchone()["c"]
        with_deposit = conn.execute("SELECT COUNT(*) AS c FROM usuarios WHERE total_depositado > 0").fetchone()["c"]
        total = conn.execute("SELECT COALESCE(SUM(total_depositado), 0) AS s FROM usuarios").fetchone()["s"]
        balance = conn.execute("SELECT COALESCE(SUM(saldo), 0) AS s FROM usuarios").fetchone()["s"]
        invested = conn.execute("SELECT COALESCE(SUM(invertido), 0) AS s FROM usuarios").fetchone()["s"]
        earnings = conn.execute("SELECT COALESCE(SUM(ganancias), 0) AS s FROM usuarios").fetchone()["s"]
        withdrawn = conn.execute("SELECT COALESCE(SUM(total_retirado), 0) AS s FROM usuarios").fetchone()["s"]
        conn.close()

        text = (
            "👥 *RESUMEN DE USUARIOS*\n\n"
            f"👤 Usuarios registrados: *{count}*\n"
            f"💰 Usuarios que han depositado: *{with_deposit}*\n\n"
            f"📥 Total depositado: *{money(total)} USDT*\n"
            f"💵 Saldo disponible de usuarios: *{money(balance)} USDT*\n"
            f"📈 Capital actualmente invertido: *{money(invested)} USDT*\n"
            f"🎁 Ganancias acumuladas: *{money(earnings)} USDT*\n"
            f"💸 Total retirado: *{money(withdrawn)} USDT*"
        )
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=back_inline())
        return

    if data == "admin_deposits":
        conn = db()
        total_count = conn.execute("SELECT COUNT(*) AS c FROM depositos").fetchone()["c"]
        approved_count, approved_amount = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM depositos WHERE estado='aprobado'").fetchone()
        pending_count, pending_amount = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM depositos WHERE estado='pendiente'").fetchone()
        rejected_count, rejected_amount = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM depositos WHERE estado='rechazado'").fetchone()
        conn.close()
        text = (
            "📥 *RESUMEN DE DEPÓSITOS*\n\n"
            f"📊 Total de solicitudes: *{total_count}*\n\n"
            f"✅ Aprobados: *{approved_count}* — *{money(approved_amount)} USDT*\n"
            f"⏳ Pendientes: *{pending_count}* — *{money(pending_amount)} USDT*\n"
            f"❌ Rechazados: *{rejected_count}* — *{money(rejected_amount)} USDT*\n\n"
            "Pulsa el botón de abajo para revisar los depósitos pendientes."
        )
        await query.edit_message_text(
            text, parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔎 Ver pendientes", callback_data="admin_deposits_pending")],
                [InlineKeyboardButton("📊 Histórico / Estadística Excel", callback_data="admin_deposits_excel")],
                [InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]
            ])
        )
        return

    if data == "admin_deposits_excel":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        conn = db()
        rows = conn.execute("""SELECT u.nombre, u.telegram_id, COALESCE(SUM(CASE WHEN d.estado='aprobado' THEN d.monto ELSE 0 END),0) total
                              FROM usuarios u LEFT JOIN depositos d ON d.telegram_id=u.telegram_id
                              GROUP BY u.telegram_id,u.nombre ORDER BY total DESC,u.nombre ASC""").fetchall()
        conn.close()
        wb = Workbook(); ws = wb.active; ws.title = "Depósitos por usuario"
        ws.append(["Nombre", "ID Telegram", "Total depositado aprobado (USDT)"])
        for r in rows:
            ws.append([r["nombre"] or "Sin nombre", r["telegram_id"], float(r["total"] or 0)])
        ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions
        ws.column_dimensions["A"].width = 30; ws.column_dimensions["B"].width = 18; ws.column_dimensions["C"].width = 34
        output = BytesIO(); wb.save(output); output.seek(0)
        await context.bot.send_document(chat_id=user_id, document=InputFile(output, filename=f"historico_depositos_{local_today_str()}.xlsx"), caption="📊 Histórico de depósitos externos aprobados por usuario. No incluye ganancias reinvertidas ni capital de inversión.")
        await query.answer("Excel generado y enviado.")
        return

    if data == "admin_deposits_pending":
        conn = db()
        rows = conn.execute("SELECT * FROM depositos WHERE estado='pendiente' ORDER BY id DESC LIMIT 20").fetchall()
        conn.close()
        if not rows:
            text = "📥 *DEPÓSITOS PENDIENTES*\n\nNo hay depósitos pendientes."
        else:
            text = "📥 *DEPÓSITOS PENDIENTES*\n\n"
            for r in rows:
                text += (f"Usuario `{r['telegram_id']}`\n"
                         f"Monto: *{money(r['monto'])} USDT*\n"
                         f"TX: `{r['tx_hash']}`\n\n")
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Depósitos", callback_data="admin_deposits")],[InlineKeyboardButton("🏠 Panel", callback_data="admin_home")]]))
        return

    if data == "admin_withdrawals":
        conn = db()
        total_count = conn.execute("SELECT COUNT(*) AS c FROM retiros").fetchone()["c"]
        pending_count, pending_amount = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM retiros WHERE estado='pendiente'").fetchone()
        approved_count, approved_amount = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM retiros WHERE estado='aprobado'").fetchone()
        rejected_count, rejected_amount = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM retiros WHERE estado='rechazado'").fetchone()
        conn.close()
        text = (
            "📤 *RESUMEN DE RETIROS*\n\n"
            f"📊 Total de solicitudes: *{total_count}*\n\n"
            f"⏳ Pendientes: *{pending_count}* — *{money(pending_amount)} USDT*\n"
            f"✅ Aprobados: *{approved_count}* — *{money(approved_amount)} USDT*\n"
            f"❌ Rechazados: *{rejected_count}* — *{money(rejected_amount)} USDT*\n\n"
            f"💸 Total retirado aprobado: *{money(approved_amount)} USDT*"
        )
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔎 Ver pendientes", callback_data="admin_withdrawals_pending")],[InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]]))
        return

    if data == "admin_withdrawals_pending":
        conn = db()
        rows = conn.execute("SELECT * FROM retiros WHERE estado='pendiente' ORDER BY id DESC LIMIT 20").fetchall()
        conn.close()
        if not rows:
            text = "📤 *RETIROS PENDIENTES*\n\nNo hay retiros pendientes."
        else:
            text = "📤 *RETIROS PENDIENTES*\n\n"
            for r in rows:
                text += (f"#{r['id']} — Usuario `{r['telegram_id']}`\n"
                         f"Monto: *{money(r['monto'])} USDT*\n"
                         f"Dirección: `{r['direccion']}`\n\n")
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Retiros", callback_data="admin_withdrawals")],[InlineKeyboardButton("🏠 Panel", callback_data="admin_home")]]))
        return

    if data == "admin_investments":
        conn = db()
        active_count = conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]
        active_capital = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]
        total_capital = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones").fetchone()["s"]
        profit = conn.execute("SELECT COALESCE(SUM(ganancia_acumulada),0) s FROM inversiones").fetchone()["s"]
        finished = conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='finalizada'").fetchone()["c"]
        conn.close()
        daily = float(active_capital) * get_current_quota_decimal()
        text = (
            "📈 *RESUMEN DE INVERSIONES*\n\n"
            f"🟢 Inversiones activas: *{active_count}*\n"
            f"💰 Capital actualmente invertido: *{money(active_capital)} USDT*\n"
            f"📊 Capital invertido histórico: *{money(total_capital)} USDT*\n"
            f"🎁 Ganancias acumuladas: *{money(profit)} USDT*\n"
            f"🏁 Planes finalizados: *{finished}*\n"
            "📅 Rendimiento diario: *variable* según la cuota seleccionada por el administrador.\n"
            f"🎯 Objetivo de cada plan: 200% del capital inicial"
        )
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]]))
        return

    if data == "admin_status":
        conn = db()
        users = conn.execute("SELECT COUNT(*) c FROM usuarios").fetchone()["c"]
        approved_dep = conn.execute("SELECT COALESCE(SUM(monto),0) s FROM depositos WHERE estado='aprobado'").fetchone()["s"]
        pending_dep = conn.execute("SELECT COALESCE(SUM(monto),0) s FROM depositos WHERE estado='pendiente'").fetchone()["s"]
        active_capital = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]
        earnings = conn.execute("SELECT COALESCE(SUM(ganancia_acumulada),0) s FROM inversiones").fetchone()["s"]
        pending_wd = conn.execute("SELECT COALESCE(SUM(monto),0) s FROM retiros WHERE estado='pendiente'").fetchone()["s"]
        approved_wd = conn.execute("SELECT COALESCE(SUM(monto),0) s FROM retiros WHERE estado='aprobado'").fetchone()["s"]
        conn.close()
        text = (
            "📊 *RESUMEN GENERAL DEL SISTEMA*\n\n"
            f"👥 Usuarios: *{users}*\n"
            f"📥 Depósitos aprobados: *{money(approved_dep)} USDT*\n"
            f"⏳ Depósitos pendientes: *{money(pending_dep)} USDT*\n"
            f"📈 Capital invertido activo: *{money(active_capital)} USDT*\n"
            f"🎁 Ganancias acumuladas: *{money(earnings)} USDT*\n"
            f"📤 Retiros pendientes: *{money(pending_wd)} USDT*\n"
            f"💸 Retiros aprobados: *{money(approved_wd)} USDT*\n\n"
            "🟢 Bot: activo\n"
            "📊 Rendimiento diario: *variable*"
        )
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=back_inline())
        return

    if data == "admin_broadcast":
        context.user_data["admin_broadcast"] = True
        await query.edit_message_text(
            "📢 *ENVIAR MENSAJE A TODOS*\n\n"
            "Escribe ahora el mensaje que quieres enviar a todos los usuarios registrados.\n\n"
            "⚠️ El mensaje se enviará a todos los usuarios que tengan una cuenta en el bot.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="admin_home")]])
        )
        return

    if data == "admin_sustainability":
        await show_sustainability_panel(query)
        return

    if data == "sustain_cancel":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        context.user_data.pop("await_sustainability_fund", None)
        await query.answer("Registro del fondo cancelado.")
        await send_admin_menu(user_id, context)
        return

    if data == "sustain_enter_fund":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        context.user_data["await_sustainability_fund"] = True
        previous = previous_daily_fund()
        previous_line = (
            f"📆 Fondo introducido el día anterior ({previous['date']}): *{money(previous['amount'])} USDT*\n\n"
            if previous else "📆 No hay un fondo registrado de un día anterior.\n\n"
        )
        await query.edit_message_text(
            "✏️ *REGISTRO DIARIO DEL FONDO EXTERNO*\n\n"
            f"Fecha: *{local_today_str()}*\n"
            + previous_line
            + "Consulta el saldo total real de la billetera y envía aquí el importe en USDT.\n\n"
            "Ejemplo: `12500.75`\n\nEscribe /cancelar para salir.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="sustain_cancel")]])
        )
        return

    if data.startswith("sustain_") and data != "sustain_enter_fund":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        try:
            code = int(data.rsplit("_", 1)[1]); rate_decimal = code / 10000.0
        except ValueError:
            await query.answer("Cuota inválida.", show_alert=True); return
        if rate_decimal not in [round(x/100.0, 6) for x in DAILY_QUOTA_OPTIONS]:
            await query.answer("Cuota no disponible.", show_alert=True); return
        # Igual que en Cuotas Diarias: el primer toque muestra el importe calculado
        # en verde durante 10 segundos; después el botón vuelve al porcentaje.
        estimate = _quota_estimate_for_pct(rate_decimal * 100.0)
        preview_key = f"{query.message.chat_id}:{query.message.message_id}"
        preview_token = uuid.uuid4().hex
        context.application.bot_data.setdefault("_sustain_preview_active", {})[preview_key] = preview_token
        await query.answer(f"Importe calculado: {money(estimate)} USDT")
        await query.edit_message_reply_markup(
            reply_markup=sustainability_keyboard(rate_decimal * 100.0, estimate)
        )
        context.application.create_task(
            _restore_sustainability_keyboard(
                context.application.bot, query.message.chat_id, query.message.message_id,
                application=context.application, token=preview_token,
            ),
            name=f"restore_sustainability_{preview_key}",
        )
        return

    if data == "admin_quotas":
        await show_daily_quotas(query)
        return

    if data == "admin_profit":
        await show_daily_payment_info(query, context)
        return

    if data.startswith("calcquota_"):
        if get_today_wallet_fund() is None:
            await query.answer("Por favor, registre primero el monto en Sostenibilidad Económica.", show_alert=True)
            await show_daily_payment_info(query, context)
            return
        try:
            code = int(data.rsplit("_", 1)[1])
            rate_decimal = code / 10000.0
        except ValueError:
            await query.answer("Cuota inválida.", show_alert=True)
            return
        if rate_decimal not in [round(x/100.0, 6) for x in DAILY_QUOTA_OPTIONS]:
            await query.answer("Cuota no disponible.", show_alert=True)
            return
        conn = db()
        active_capital = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]
        active_count = conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]
        conn.close()
        due = float(active_capital) * rate_decimal
        await query.edit_message_text(
            "💰 *PAGO DIARIO — CÁLCULO INFORMATIVO*\n\n"
            f"📊 Cuota seleccionada: *{quota_label(rate_decimal)}*\n"
            f"📈 Capital total actualmente invertido: *{money(active_capital)} USDT*\n"
            f"👥 Inversiones activas: *{active_count}*\n"
            f"💵 Total que correspondería pagar hoy: *{money(due)} USDT*\n\n"
            "ℹ️ Este cálculo *NO acredita fondos*, *NO cambia saldos* y *NO envía imágenes*.\n\n"
            "Para acreditar las ganancias debes utilizar *📊 Cuotas Diarias*.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💰 Volver a Pago Diario", callback_data="admin_profit")],
                [InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]
            ])
        )
        return

    if data.startswith("quota_confirm_preview_"):
        try:
            code = int(data.rsplit("_", 1)[1])
            rate_decimal = code / 10000.0
        except ValueError:
            await query.answer("Cuota inválida.", show_alert=True); return
        await request_quota_confirmation(query, rate_decimal, context)
        return

    if data == "cancel_quota_preview":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        await query.answer("Operación cancelada. No se realizó ningún pago.")
        await show_daily_quotas(query)
        return

    if data.startswith("confirmquota_"):
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        try:
            code = int(data.rsplit("_", 1)[1])
            rate_decimal = code / 10000.0
        except ValueError:
            await query.answer("Cuota inválida.", show_alert=True); return
        await execute_quota_callback(query, context, rate_decimal)
        return

    if data.startswith("quota_"):
        try:
            code = int(data.rsplit("_", 1)[1])
            rate_decimal = code / 10000.0
        except ValueError:
            await query.answer("Cuota inválida.", show_alert=True); return
        await process_quota_callback(query, context, rate_decimal)
        return

    if data == "admin_unlock_restore":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        if not is_maintenance():
            await query.edit_message_text("🔓 El bot ya está desbloqueado.", reply_markup=admin_keyboard()); return
        try:
            await restore_lock_backup(context.application)
        except Exception as e:
            await query.edit_message_text(
                f"❌ *NO SE PUDO RESTAURAR EL RESPALDO DEL BLOQUEO*\n\n`{e}`\n\n"
                "El bot sigue bloqueado para evitar cambios accidentales. Puedes usar ♻️ Restaurar respaldo para subir el `.db` manualmente.",
                parse_mode="Markdown",
                reply_markup=admin_keyboard()
            )
            return
        set_maintenance(False)
        sent=failed=0
        conn=db(); rows=conn.execute("SELECT telegram_id FROM usuarios WHERE telegram_id != ?",(ADMIN_TELEGRAM_ID,)).fetchall(); conn.close()
        for row in rows:
            try:
                if await send_image_to_user(context.bot, row["telegram_id"], UNLOCK_IMAGE):
                    sent += 1
                else:
                    failed += 1
            except Exception as e: failed+=1; print(e)
        await query.edit_message_text(
            f"♻️ *RESPALDO RESTAURADO*\n\n"
            "La base volvió al estado exacto que tenía cuando el bot fue bloqueado.\n\n"
            f"🔓 Bot desbloqueado.\nUsuarios notificados: {sent}\nNo enviados: {failed}",
            parse_mode="Markdown", reply_markup=admin_keyboard()
        )
        return

    if data == "admin_unlock_no_restore":
        if not is_admin(user_id):
            await query.answer("⛔ No autorizado.", show_alert=True); return
        if not is_maintenance():
            await query.edit_message_text("🔓 El bot ya está desbloqueado.", reply_markup=admin_keyboard()); return
        set_maintenance(False)
        sent=failed=0
        conn=db(); rows=conn.execute("SELECT telegram_id FROM usuarios WHERE telegram_id != ?",(ADMIN_TELEGRAM_ID,)).fetchall(); conn.close()
        for row in rows:
            try:
                if await send_image_to_user(context.bot, row["telegram_id"], UNLOCK_IMAGE):
                    sent += 1
                else:
                    failed += 1
            except Exception as e: failed+=1; print(e)
        await query.edit_message_text(
            f"🔓 *BOT DESBLOQUEADO SIN RESTAURAR*\n\n"
            "Se conservaron todos los cambios realizados mientras el bot estuvo bloqueado.\n\n"
            f"Usuarios notificados: {sent}\nNo enviados: {failed}",
            parse_mode="Markdown", reply_markup=admin_keyboard()
        )
        return

    if data == "admin_home":
        context.user_data.pop("admin_broadcast", None)
        await send_admin_menu(
            ADMIN_TELEGRAM_ID,
            context
        )
        return

    # -----------------------------------------------------
    # APROBAR/RECHAZAR DEPÓSITO
    # -----------------------------------------------------

    if data.startswith("dep_approve_"):
        deposit_id = int(data.rsplit("_", 1)[1])

        conn = db()
        row = conn.execute(
            "SELECT * FROM depositos WHERE id = ?",
            (deposit_id,)
        ).fetchone()

        if not row or row["estado"] != "pendiente":
            conn.close()
            await query.answer(
                "Este depósito ya fue procesado.",
                show_alert=True
            )
            return

        amount = float(row["monto"])
        uid = row["telegram_id"]

        conn.execute("""
            UPDATE depositos
            SET estado='aprobado', fecha_revision=?, revisado_por=?
            WHERE id=?
        """, (now_iso(), user_id, deposit_id))

        conn.execute("""
            UPDATE usuarios
            SET saldo = saldo + ?,
                total_depositado = total_depositado + ?
            WHERE telegram_id = ?
        """, (amount, amount, uid))

        conn.commit()
        conn.close()

        add_movement(
            uid,
            "deposito",
            amount,
            "Depósito aprobado"
        )

        plan_amount = float(row["plan_monto"] or 0)
        plan_line = f"\n💎 Plan disponible para invertir: *{money(plan_amount)} USDT*" if plan_amount > 0 else ""

        await query.edit_message_text(
            "✅ *DEPÓSITO APROBADO*\n\n"
            f"Monto acreditado: *{money(amount)} USDT*" + plan_line,
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "⬅️ Panel",
                    callback_data="admin_home"
                )]
            ])
        )

        try:
            await context.bot.send_message(
                chat_id=uid,
                text=(
                    "✅ *DEPÓSITO APROBADO*\n\n"
                    f"Tu depósito de *{money(amount)} USDT* fue aprobado y acreditado a tu saldo."
                    + (f"\n\n🚀 Tu Plan {money(plan_amount)} USDT ya está disponible para invertir desde el botón *🚀 Invertir Plan* del menú principal." if plan_amount > 0 else "")
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"Error notificando aprobación de depósito: {e}")

        return

    if data.startswith("dep_reject_"):
        deposit_id = int(data.rsplit("_", 1)[1])

        conn = db()
        row = conn.execute(
            "SELECT * FROM depositos WHERE id=?",
            (deposit_id,)
        ).fetchone()

        if not row or row["estado"] != "pendiente":
            conn.close()
            await query.answer(
                "Este depósito ya fue procesado.",
                show_alert=True
            )
            return

        conn.execute("""
            UPDATE depositos
            SET estado='rechazado', fecha_revision=?, revisado_por=?
            WHERE id=?
        """, (now_iso(), user_id, deposit_id))
        conn.commit()
        conn.close()

        await query.edit_message_text(
            "❌ *DEPÓSITO RECHAZADO*",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "⬅️ Panel",
                    callback_data="admin_home"
                )]
            ])
        )

        try:
            await context.bot.send_message(
                chat_id=row["telegram_id"],
                text=(
                    "❌ *DEPÓSITO RECHAZADO*\n\n"
                    "El depósito fue rechazado. "
                    "Contacta al administrador si necesitas revisar el caso."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"Error notificando rechazo: {e}")

        return

    # -----------------------------------------------------
    # APROBAR/RECHAZAR RETIRO
    # -----------------------------------------------------

    if data.startswith("wd_approve_"):
        withdrawal_id = int(data.rsplit("_", 1)[1])

        conn = db()
        row = conn.execute(
            "SELECT * FROM retiros WHERE id=?",
            (withdrawal_id,)
        ).fetchone()

        if not row or row["estado"] != "pendiente":
            conn.close()
            await query.answer(
                "Este retiro ya fue procesado.",
                show_alert=True
            )
            return

        conn.execute("""
            UPDATE retiros
            SET estado='aprobado', fecha_revision=?, revisado_por=?
            WHERE id=?
        """, (now_iso(), user_id, withdrawal_id))

        conn.execute("""
            UPDATE usuarios
            SET total_retirado = total_retirado + ?
            WHERE telegram_id=?
        """, (row["monto"], row["telegram_id"]))

        conn.commit()
        conn.close()

        add_movement(
            row["telegram_id"],
            "retiro",
            row["monto"],
            f"Retiro #{withdrawal_id} aprobado"
        )

        fee = round(float(row["monto"]) * WITHDRAWAL_FEE_RATE, 2)
        net = round(float(row["monto"]) - fee, 2)
        await query.edit_message_text(
            f"✅ *RETIRO #{withdrawal_id} APROBADO*\n\n"
            f"Monto solicitado: *{money(row['monto'])} USDT*\n"
            f"Comisión (3%): *{money(fee)} USDT*\n"
            f"Neto enviado: *{money(net)} USDT*\n\n"
            "El administrador debe realizar el envío a la dirección indicada.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "⬅️ Panel",
                    callback_data="admin_home"
                )]
            ])
        )

        try:
            await context.bot.send_message(
                chat_id=row["telegram_id"],
                text=(
                    "✅ *RETIRO APROBADO*\n\n"
                    f"Solicitud #{withdrawal_id}.\n"
                    f"Monto solicitado: *{money(row['monto'])} USDT*\n"
                    f"Comisión (3%): *{money(fee)} USDT*\n"
                    f"Neto a recibir: *{money(net)} USDT*\n\n"
                    "El envío será procesado por el administrador."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"Error notificando retiro aprobado: {e}")

        return

    if data.startswith("wd_reject_"):
        withdrawal_id = int(data.rsplit("_", 1)[1])

        conn = db()
        row = conn.execute(
            "SELECT * FROM retiros WHERE id=?",
            (withdrawal_id,)
        ).fetchone()

        if not row or row["estado"] != "pendiente":
            conn.close()
            await query.answer(
                "Este retiro ya fue procesado.",
                show_alert=True
            )
            return

        conn.execute("""
            UPDATE retiros
            SET estado='rechazado', fecha_revision=?, revisado_por=?
            WHERE id=?
        """, (now_iso(), user_id, withdrawal_id))

        conn.execute("""
            UPDATE usuarios
            SET saldo = saldo + ?, ganancias_disponibles = ganancias_disponibles + ?
            WHERE telegram_id=?
        """, (row["monto"], row["monto"], row["telegram_id"]))

        conn.commit()
        conn.close()

        add_movement(
            row["telegram_id"],
            "devolucion_retiro",
            row["monto"],
            f"Retiro #{withdrawal_id} rechazado; saldo devuelto"
        )

        await query.edit_message_text(
            f"❌ *RETIRO #{withdrawal_id} RECHAZADO*\n\n"
            "El saldo fue devuelto al usuario.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "⬅️ Panel",
                    callback_data="admin_home"
                )]
            ])
        )

        try:
            await context.bot.send_message(
                chat_id=row["telegram_id"],
                text=(
                    "❌ *RETIRO RECHAZADO*\n\n"
                    f"El retiro #{withdrawal_id} fue rechazado y "
                    f"{money(row['monto'])} USDT fueron devueltos a tu saldo."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"Error notificando retiro rechazado: {e}")

        return

    # -----------------------------------------------------
    # USUARIO
    # -----------------------------------------------------

    if data == "user_home":
        # Cancelar soporte debe cancelar realmente el modo de captura;
        # las siguientes opciones del menú no deben interpretarse como soporte.
        context.user_data.pop("support_waiting", None)
        await send_user_menu(
            user_id,
            context,
            "🏦 *MENÚ PRINCIPAL*\n\nSelecciona una opción:"
        )
        return

    if data == "user_account":
        await show_account(query)
        return

    if data == "user_invest":
        await show_investments(query)
        return

    if data == "user_plans":
        await show_plans(query)
        return

    if data == "user_invest_available":
        await show_available_plans(query)
        return

    if data.startswith("plan_"):
        try:
            amount = float(data.split("_", 1)[1])
        except ValueError:
            await query.answer("Plan inválido.", show_alert=True)
            return
        await select_plan(query, amount)
        return

    if data.startswith("confirm_plan_"):
        try:
            amount = float(data.split("_", 2)[2])
        except ValueError:
            await query.answer("Plan inválido.", show_alert=True)
            return
        await confirm_plan_investment(query, amount)
        return

    if data.startswith("deposit_plan_"):
        try:
            amount = float(data.split("_", 2)[2])
        except ValueError:
            await query.answer("Plan inválido.", show_alert=True)
            return
        await start_plan_deposit(query, context, amount)
        return

    if data.startswith("invest_deposit_"):
        try:
            deposit_id = int(data.rsplit("_", 1)[1])
        except ValueError:
            await query.answer("Plan inválido.", show_alert=True)
            return
        await invest_available_plan(query, deposit_id)
        return

    if data == "user_new_investment":
        await show_plans(query)
        return

    if data == "user_confirm_invest":
        await confirm_investment(query)
        return

    if data == "user_referrals":
        await show_referrals(query, context)
        return

    if data == "user_reinvest":
        await show_reinvest(query)
        return

    if data.startswith("reinvest_"):
        try:
            amount=float(data.split("_",1)[1])
        except ValueError:
            await query.answer("Plan inválido.", show_alert=True); return
        await perform_reinvestment(query, amount)
        return

    if data == "user_support":
        await show_support(query, context)
        return

    if data == "user_history":
        await show_history(query)
        return

    if data == "user_history_gains":
        await show_user_daily_gains(query)
        return

    if data == "user_history_referrals":
        await show_user_referral_bonus_history(query)
        return

    if data == "user_history_deposits":
        await show_user_deposit_history(query)
        return

    if data == "user_history_withdrawals":
        await show_user_withdraw_history(query)
        return

    if data == "user_history_investments":
        await show_user_investment_history(query)
        return

    if data == "user_info":
        await show_info(query)
        return

    if data == "user_deposit":
        await query.edit_message_text(
            "💰 *NUEVO DEPÓSITO*\n\n"
            "🟢 *WALLET DE DEPÓSITO*\n"
            f"`{USDT_TRC20_ADDRESS or 'NO CONFIGURADA'}`\n\n"
            "Puedes elegir un plan para que el monto quede fijado automáticamente.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💎 Ver Planes de Inversión", callback_data="user_plans")],
                [InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
            ])
        )
        context.user_data.clear()
        return

    if data == "withdraw_cancel":
        context.user_data.clear()
        await query.edit_message_text(
            "❌ *RETIRO CANCELADO*\n\nNo se ha descontado ningún importe de tu saldo.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]])
        )
        return

    if data == "withdraw_confirm":
        amount = float(context.user_data.get("withdraw_amount", 0) or 0)
        row = get_user(user_id)
        registered_wallet = (row["wallet_retiro"] or "").strip() if row else ""
        if amount < MIN_WITHDRAWAL or not registered_wallet:
            context.user_data.clear()
            await query.edit_message_text("⚠️ No se pudo confirmar el retiro. Verifica que tengas una wallet TRC20 registrada y que el monto cumpla el mínimo.")
            return
        can_withdraw, remaining = withdrawal_wait_info(user_id)
        if not can_withdraw:
            context.user_data.clear()
            await query.edit_message_text(
                "⏳ *RETIRO SEMANAL*\n\n"
                f"Ya realizaste una solicitud de retiro.\nPodrás solicitar otro retiro en aproximadamente *{withdrawal_wait_text(remaining)}*.",
                parse_mode="Markdown"
            )
            return
        gains_available = float(row["ganancias_disponibles"] or 0) if row else 0.0
        if amount > gains_available:
            context.user_data.clear()
            await query.edit_message_text(
                f"⚠️ Solo puedes retirar ganancias disponibles.\nDisponible para retirar: {money(gains_available)} USDT.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]])
            )
            return
        context.user_data["withdraw_amount"] = amount
        await query.edit_message_text("⏳ *PROCESANDO SOLICITUD DE RETIRO...*", parse_mode="Markdown")
        class _FakeUpdate:
            def __init__(self, message, user): self.message=message; self.effective_user=user
        await finish_withdraw_manual(_FakeUpdate(query.message, query.from_user), context, registered_wallet)
        return

    if data == "user_withdraw":
        await query.edit_message_text(
            "💸 *RETIRO*\n\n"
            "Escribe ahora el monto que deseas retirar.\n"
            "Tu wallet de retiro registrada se utilizará automáticamente.",
            parse_mode="Markdown"
        )
        context.user_data.clear()
        context.user_data["manual_flow"] = "withdraw_amount"
        return


# =========================================================
# TEXTO PRIVADO
# =========================================================

async def private_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private_only(update):
        return
    if await maintenance_guard(update):
        return
    if update.effective_user and not is_admin(update.effective_user.id):
        conn = db()
        conn.execute("UPDATE usuarios SET last_activity=? WHERE telegram_id=?", (now_iso(), update.effective_user.id))
        conn.commit(); conn.close()
    text = (update.message.text or "").strip()
    if not text:
        return

    if is_admin(update.effective_user.id) and context.user_data.get("await_sustainability_fund"):
        if text == "/cancelar":
            context.user_data.pop("await_sustainability_fund", None)
            await update.message.reply_text("❌ Registro cancelado.", reply_markup=admin_keyboard())
            return
        admin_menu_texts = {
            "👥 Usuarios", "📥 Depósitos", "📤 Retiros", "📈 Inversiones",
            "💾 Crear respaldo", "♻️ Restaurar respaldo", "🔒 Bloquear bot",
            "🔓 Desbloquear bot", "📊 Cuotas Diarias", "📅 Cuotas Mensuales",
            "📊 Sostenibilidad\nEconómica", "📜 Historial General", "📊 Estado",
            "📢 Enviar mensaje",
        }
        if text in admin_menu_texts or text.startswith("📥 Depositado:"):
            # Se abandona la captura y el texto sigue al enrutador normal del panel.
            context.user_data.pop("await_sustainability_fund", None)
        else:
            try:
                amount = float(text.strip().replace(" ", "").replace(",", "."))
                if amount <= 0 or not math.isfinite(amount):
                    raise ValueError
            except (ValueError, TypeError):
                await update.message.reply_text(
                    "⚠️ Importe inválido. Envía un fondo mayor que cero, por ejemplo `12500.75`, o escribe /cancelar.",
                    parse_mode="Markdown",
                )
                return
            today = local_today_str()
            conn = db()
            previous = conn.execute(
                "SELECT fecha, monto FROM fondos_diarios WHERE fecha < ? ORDER BY fecha DESC LIMIT 1", (today,)
            ).fetchone()
            if previous and amount <= float(previous["monto"] or 0):
                conn.close()
                await update.message.reply_text(
                    f"⚠️ El fondo declarado para hoy debe ser mayor que el último fondo registrado ({money(float(previous['monto'] or 0))} USDT, fecha {previous['fecha']}).\n\n"
                    "Introduce el saldo real actualizado de la billetera. No declares una cifra mayor si el dinero no existe realmente.",
                    parse_mode="Markdown",
                )
                return
            conn.execute(
                "INSERT OR REPLACE INTO fondos_diarios(fecha,monto,registrado_por,fecha_registro) VALUES(?,?,?,?)",
                (today, amount, update.effective_user.id, now_iso()),
            )
            conn.commit()
            conn.close()
            context.user_data.pop("await_sustainability_fund", None)
            await update.message.reply_text(
                f"✅ Fondo diario registrado: *{money(amount)} USDT* para {today}.",
                parse_mode="Markdown",
                reply_markup=admin_keyboard(),
            )
            class _SustainabilityTextQuery:
                def __init__(self, message, user):
                    self.message = message
                    self.from_user = user
                async def edit_message_text(self, *args, **kwargs):
                    return await update.message.reply_text(*args, **kwargs)
                async def answer(self, *args, **kwargs):
                    return None
            await show_sustainability_panel(_SustainabilityTextQuery(update.message, update.effective_user))
            return

    if not is_admin(update.effective_user.id):
        row = get_user(update.effective_user.id)
        if not row:
            ensure_user(update.effective_user)
            row = get_user(update.effective_user.id)
        if not registration_complete(update.effective_user.id):
            handled = await registration_text(update, context, text)
            if handled:
                return
            return
        joined, _, _ = await user_joined_required_channels(context.bot, update.effective_user.id)
        if not joined:
            await send_channel_join_gate(update.effective_chat.id, context, update.effective_user.id)
            return

    # HISTORIAL GENERAL ADMIN: procesar este botón antes de cualquier consulta
    # pendiente por ID, para que una bandera antigua no lo bloquee.
    if is_admin(update.effective_user.id) and text == "📜 Historial General":
        for key in ("await_admin_daily_user_id", "await_admin_ref_direct_user_id", "await_admin_ref_indirect_user_id", "await_admin_deposit_user_id", "await_admin_withdraw_user_id", "await_admin_invest_user_id"):
            context.user_data.pop(key, None)
        class AdminHistoryTextQuery:
            def __init__(self, message, user):
                self.message = message
                self.from_user = user
            async def edit_message_text(self, *args, **kwargs):
                return await update.message.reply_text(*args, **kwargs)
            async def answer(self, *args, **kwargs):
                return None
        await show_admin_history_menu(AdminHistoryTextQuery(update.message, update.effective_user))
        return

    if is_admin(update.effective_user.id) and context.user_data.get("support_reply_user_id"):
        target = int(context.user_data.pop("support_reply_user_id"))
        try:
            await context.bot.send_message(chat_id=target, text=("💬 RESPUESTA DE SOPORTE\n\n" + text))
            await update.message.reply_text("✅ Respuesta enviada al usuario.", reply_markup=admin_keyboard())
        except Exception as e:
            await update.message.reply_text(f"⚠️ No se pudo enviar la respuesta: {e}", reply_markup=admin_keyboard())
        return

    if is_admin(update.effective_user.id) and context.user_data.get("withdraw_admin_action"):
        action=context.user_data.get("withdraw_admin_action"); wid=int(context.user_data.get("withdraw_admin_id",0))
        if text == "/cancelar":
            context.user_data.pop("withdraw_admin_action",None); context.user_data.pop("withdraw_admin_id",None); await update.message.reply_text("❌ Acción cancelada.",reply_markup=admin_keyboard()); return
        if action == "reject":
            conn=db(); row=conn.execute("SELECT * FROM retiros WHERE id=? AND estado='pendiente'",(wid,)).fetchone()
            if not row: conn.close(); await update.message.reply_text("⚠️ Retiro no disponible.",reply_markup=admin_keyboard()); context.user_data.clear(); return
            conn.execute("UPDATE retiros SET estado='rechazado',fecha_revision=?,revisado_por=? WHERE id=?",(now_iso(),update.effective_user.id,wid))
            conn.execute("UPDATE usuarios SET saldo=saldo+?,ganancias_disponibles=ganancias_disponibles+? WHERE telegram_id=?",(row['monto'],row['monto'],row['telegram_id']))
            conn.commit(); conn.close(); add_movement(row['telegram_id'],'devolucion_retiro',row['monto'],f'Retiro #{wid} rechazado')
            context.user_data.clear(); await update.message.reply_text(f"❌ Retiro #{wid} rechazado y saldo devuelto.",reply_markup=admin_keyboard())
            try: await context.bot.send_message(chat_id=row['telegram_id'],text=f"❌ *RETIRO RECHAZADO*\n\nSolicitud #{wid}.\nMotivo: {text}\n\n{money(row['monto'])} USDT fueron devueltos a tus ganancias disponibles.",parse_mode="Markdown")
            except Exception as e: print(e)
            return
        if action == "approve":
            context.user_data["withdraw_admin_message"]=text; context.user_data["withdraw_admin_action"]="approve_photo"
            await update.message.reply_text("📸 Ahora envía la captura del comprobante de pago.",reply_markup=admin_keyboard()); return

    if is_admin(update.effective_user.id) and context.user_data.get("admin_payment_info"):
        if text == "/cancelar":
            context.user_data.pop("admin_payment_info", None)
            await update.message.reply_text("❌ Cálculo cancelado.", reply_markup=admin_keyboard())
            return
        try:
            rate_decimal = parse_quota(text)
        except ValueError as e:
            await update.message.reply_text("⚠️ " + str(e) + " Ejemplo válido: 0,30", reply_markup=admin_keyboard())
            return
        context.user_data.pop("admin_payment_info", None)
        # cálculo informativo únicamente
        conn=db(); active_capital=conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]; active=conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]; conn.close()
        due=float(active_capital)*rate_decimal
        await update.message.reply_text(
            "💰 *PAGO DIARIO — CÁLCULO INFORMATIVO*\n\n"
            f"📈 Capital total actualmente invertido: *{money(active_capital)} USDT*\n"
            f"👥 Inversiones activas: *{active}*\n"
            f"📊 Cuota consultada: *{quota_label(rate_decimal)}*\n"
            f"💵 Total que correspondería pagar hoy: *{money(due)} USDT*\n\n"
            "ℹ️ Este cálculo NO acredita fondos, NO cambia saldos y NO envía imágenes.",
            parse_mode="Markdown", reply_markup=admin_keyboard())
        return

    # El administrador no entra nunca en el flujo de usuario.
    if is_admin(update.effective_user.id) and context.user_data.get("admin_broadcast"):
        if text == "/cancelar":
            context.user_data.pop("admin_broadcast", None)
            await update.message.reply_text("❌ Envío cancelado.", reply_markup=admin_keyboard())
            return

        context.user_data.pop("admin_broadcast", None)
        conn = db()
        rows = conn.execute("SELECT telegram_id FROM usuarios ORDER BY id ASC").fetchall()
        conn.close()

        sent = 0
        failed = 0
        for row in rows:
            try:
                await context.bot.send_message(
                    chat_id=row["telegram_id"],
                    text=("📢 MENSAJE DEL ADMINISTRADOR\n\n" + text)
                )
                sent += 1
            except Exception as e:
                failed += 1
                print(f"⚠️ No se pudo enviar mensaje a {row['telegram_id']}: {e}")

        await update.message.reply_text(
            "✅ *MENSAJE ENVIADO*\n\n"
            f"👥 Usuarios encontrados: *{len(rows)}*\n"
            f"✅ Enviados correctamente: *{sent}*\n"
            f"⚠️ No enviados: *{failed}*",
            parse_mode="Markdown",
            reply_markup=admin_keyboard()
        )
        return

    if is_admin(update.effective_user.id) and context.user_data.get("admin_payment_info"):
        if text == "/cancelar":
            context.user_data.pop("admin_payment_info", None)
            await update.message.reply_text("❌ Consulta cancelada.", reply_markup=admin_keyboard())
            return
        rate=parse_quota(text)
        if rate is None:
            await update.message.reply_text("⚠️ Cuota inválida. Usa un valor entre 0,25 y 1,00; por ejemplo *0,35*.", parse_mode="Markdown")
            return
        conn=db(); active_capital=conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]; active_count=conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]; conn.close()
        due=float(active_capital)*rate
        context.user_data.pop("admin_payment_info",None)
        await update.message.reply_text(
            "💰 *CONSULTA DE PAGO DIARIO*\n\n"
            f"📊 Cuota consultada: *{quota_label(rate)}*\n"
            f"📈 Capital activo: *{money(active_capital)} USDT*\n"
            f"👥 Inversiones activas: *{active_count}*\n"
            f"💵 Total correspondiente: *{money(due)} USDT*\n\n"
            "ℹ️ No se ha acreditado ningún pago. Para acreditar y notificar, usa *📊 Cuotas Diarias*.",
            parse_mode="Markdown", reply_markup=admin_keyboard())
        return

    if is_admin(update.effective_user.id):
        query_flags = [
            ("await_admin_daily_user_id", show_admin_user_daily_gains, "Ganancias"),
            ("await_admin_ref_direct_user_id", lambda q, uid: show_admin_referral_history(q, uid, False), "Referidos directos"),
            ("await_admin_ref_indirect_user_id", lambda q, uid: show_admin_referral_history(q, uid, True), "Referidos indirectos"),
            ("await_admin_deposit_user_id", show_admin_deposit_history, "Depósitos"),
            ("await_admin_withdraw_user_id", show_admin_withdraw_history, "Retiros"),
            ("await_admin_invest_user_id", show_admin_investment_history, "Inversiones"),
        ]
        for flag, func, _label in query_flags:
            if context.user_data.get(flag):
                context.user_data.pop(flag, None)
                try:
                    target_id = int(text.strip())
                except ValueError:
                    await update.message.reply_text("⚠️ El ID debe ser numérico. Inténtalo nuevamente.", reply_markup=admin_keyboard())
                    context.user_data[flag] = True
                    return
                class AdminTextQuery:
                    def __init__(self, message, user): self.message=message; self.from_user=user
                    async def edit_message_text(self, *args, **kwargs): return await update.message.reply_text(*args, **kwargs)
                    async def answer(self, *args, **kwargs): return None
                await func(AdminTextQuery(update.message, update.effective_user), target_id)
                return

    if context.user_data.get("support_waiting") and not is_admin(update.effective_user.id):
        context.user_data.pop("support_waiting", None)
        user = update.effective_user
        await update.message.reply_text("⏳ Tu mensaje fue enviado al administrador. Te responderemos por este mismo chat.")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Responder", callback_data=f"support_reply_{user.id}")]])
        try:
            await context.bot.send_message(
                chat_id=ADMIN_TELEGRAM_ID,
                text=("🆘 NUEVO MENSAJE DE SOPORTE\n\n"
                      f"👤 Nombre: {user.full_name or '-'}\n"
                      f"🔢 ID Telegram: {user.id}\n"
                      f"👤 Usuario: @{user.username or '-'}\n\n"
                      f"💬 Mensaje:\n{text}"),
                reply_markup=kb
            )
        except Exception as e:
            print(f"Error enviando soporte al admin: {e}")
        return

    ensure_user(update.effective_user)

    admin_actions = {
        "👥 Usuarios": "admin_users", "📥 Depósitos": "admin_deposits",
        "📤 Retiros": "admin_withdrawals", "📈 Inversiones": "admin_investments",
        "💾 Crear respaldo": "admin_backup", "♻️ Restaurar respaldo": "admin_restore",
        "🔒 Bloquear bot": "admin_lock", "🔓 Desbloquear bot": "admin_unlock",
        "📊 Cuotas Diarias": "admin_quotas", "📅 Cuotas Mensuales": "monthly_quotas", "📊 Sostenibilidad\nEconómica": "admin_sustainability", "📜 Historial General": "admin_history_general",
        # Compatibilidad con un teclado antiguo que Telegram pudiera conservar temporalmente.
        "📊 Ganancias Diarias": "admin_history_general",
        "📊 Estado": "admin_status",
        "📢 Enviar mensaje": "admin_broadcast",
    }
    user_actions = {
        "👤 Mi cuenta": "user_account",
        "🤝 Referidos": "user_referrals", "📜 Historial": "user_history",
        "ℹ️ Información": "user_info", "💰 Planes de Inversión": "user_plans",
        "🚀 Invertir Plan": "user_invest_available",
        "🔄 Reinvertir saldo": "user_reinvest",
        "🆘 Soporte": "user_support", "📅 Cuotas Mensuales": "monthly_quotas",
        "📘 Guia de Usuario del bot de Inversion": "user_guide",
        # Compatibilidad temporal con un teclado antiguo.
    }

    # El botón superior de totales es solo informativo: al pulsarlo no ejecuta acciones.
    if is_admin(update.effective_user.id) and text.startswith("📥 Depositado:"):
        return

    # El teclado inferior funciona como panel fijo.
    if is_admin(update.effective_user.id) and text in admin_actions:
        await handle_text_panel_action(update, context, admin_actions[text])
        return
    if text in user_actions:
        if is_admin(update.effective_user.id):
            await send_admin_menu(update.effective_chat.id, context, "👑 *PANEL DE ADMINISTRACIÓN*\n\nEste usuario tiene acceso exclusivamente al panel administrativo.")
            return
        await handle_text_panel_action(update, context, user_actions[text])
        return
    if text == "💰 Depositar":
        context.user_data.clear()
        await update.message.reply_text(
            "💰 *NUEVO DEPÓSITO*\n\n"
            "🟢 *WALLET DE DEPÓSITO*\n"
            f"`{USDT_TRC20_ADDRESS or 'NO CONFIGURADA'}`\n\n"
            "Selecciona un plan y el monto del depósito quedará fijado automáticamente.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💎 Ver Planes de Inversión", callback_data="user_plans")],
                [InlineKeyboardButton("⬅️ Atrás", callback_data="user_home"), InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]
            ])
        )
        return
    if text == "💸 Retirar":
        can_withdraw, remaining = withdrawal_wait_info(update.effective_user.id)
        if not can_withdraw:
            await update.message.reply_text(
                "⏳ *RETIRO SEMANAL*\n\n"
                f"Ya realizaste una solicitud de retiro.\nPodrás solicitar otro en aproximadamente *{withdrawal_wait_text(remaining)}*.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]])
            )
            return
        context.user_data.clear()
        context.user_data["manual_flow"] = "withdraw_amount"
        row = get_user(update.effective_user.id)
        balance = float(row["saldo"]) if row else 0
        await update.message.reply_text(
            "💸 *SOLICITAR RETIRO*\n\n"
            f"Saldo disponible: *{money(balance)} USDT*\n"
            f"Mínimo: *{money(MIN_WITHDRAWAL)} USDT*\n"
            "Frecuencia: *1 retiro cada 7 días*\n"
            "Comisión: *3%* sobre el monto solicitado\n\n"
            "Escribe ahora el monto que deseas retirar. El bot calculará la comisión y el neto que recibirás.",
            parse_mode="Markdown"
        )
        return

    flow = context.user_data.get("manual_flow")
    if flow == "deposit_photo":
        await update.message.reply_text("⚠️ La captura del comprobante es obligatoria. Envía una imagen del comprobante para continuar; no se puede omitir.")
        return
    if flow == "deposit_tx_fixed":
        if len(text) < 5:
            await update.message.reply_text("⚠️ El TXID parece demasiado corto. Envíalo nuevamente.")
            return
        context.user_data["deposit_tx"] = text
        context.user_data["manual_flow"] = "deposit_photo"
        await update.message.reply_text(
            "📸 Ahora envía una *captura del comprobante*.\n\nLa captura es obligatoria para registrar el depósito. No se puede omitir.",
            parse_mode="Markdown"
        )
        return
    if flow == "deposit_amount":
        context.user_data["deposit_amount"] = None
        try:
            amount = float(text.replace(",", "."))
        except ValueError:
            await update.message.reply_text("⚠️ Introduce solamente un número.")
            return
        if amount <= 0:
            await update.message.reply_text("⚠️ El monto debe ser mayor que 0.")
            return
        context.user_data["deposit_amount"] = amount
        context.user_data["manual_flow"] = "deposit_tx"
        await update.message.reply_text("🔗 Ahora envía el *hash de la transacción (TXID)*.", parse_mode="Markdown")
        return
    if flow == "deposit_tx":
        if len(text) < 5:
            await update.message.reply_text("⚠️ El TXID parece demasiado corto. Envíalo nuevamente.")
            return
        context.user_data["deposit_tx"] = text
        context.user_data["manual_flow"] = "deposit_photo"
        await update.message.reply_text(
            "📸 Ahora envía una *captura del comprobante*.\n\nLa captura es obligatoria para registrar el depósito. No se puede omitir.",
            parse_mode="Markdown"
        )
        # La captura será atendida por el ConversationHandler cuando se use /depositar;
        # para el flujo del teclado aceptamos también la siguiente foto en photo_text_handler.
        return
    if flow == "withdraw_amount":
        try:
            amount = float(text.replace(",", "."))
        except ValueError:
            await update.message.reply_text("⚠️ Introduce un monto válido.")
            return
        if amount < MIN_WITHDRAWAL:
            await update.message.reply_text(
                f"⚠️ El retiro mínimo es de *{money(MIN_WITHDRAWAL)} USDT*.",
                parse_mode="Markdown"
            )
            return
        can_withdraw, remaining = withdrawal_wait_info(update.effective_user.id)
        if not can_withdraw:
            await update.message.reply_text(
                "⏳ *RETIRO SEMANAL*\n\n"
                f"Ya realizaste una solicitud de retiro.\n"
                f"Podrás solicitar otro retiro en aproximadamente *{withdrawal_wait_text(remaining)}*.",
                parse_mode="Markdown"
            )
            return
        balance = user_balance(update.effective_user.id)
        if amount > balance:
            await update.message.reply_text(f"⚠️ Saldo insuficiente.\nDisponible: {money(balance)} USDT")
            return
        row = get_user(update.effective_user.id)
        registered_wallet = (row["wallet_retiro"] or "").strip() if row else ""
        if not registered_wallet:
            await update.message.reply_text(
                "⚠️ No tienes una wallet de retiro registrada. Completa tu registro antes de solicitar un retiro."
            )
            context.user_data.clear()
            return
        context.user_data["withdraw_amount"] = amount
        await show_withdraw_confirmation(update, context, amount)
        return
    if flow == "withdraw_address":
        # Compatibilidad con sesiones antiguas: nunca se solicita una wallet nueva.
        row = get_user(update.effective_user.id)
        registered_wallet = (row["wallet_retiro"] or "").strip() if row else ""
        context.user_data.pop("manual_flow", None)
        if not registered_wallet:
            await update.message.reply_text("⚠️ No tienes una wallet de retiro registrada. Completa tu registro.")
            context.user_data.clear()
            return
        context.user_data["withdraw_amount"] = context.user_data.get("withdraw_amount", 0)
        await finish_withdraw_manual(update, context, registered_wallet)
        return


def _monthly_rows_by_month():
    conn = db()
    rows = conn.execute("SELECT fecha,total,inversiones,cuota FROM pagos_diarios ORDER BY fecha ASC").fetchall()
    conn.close()
    months = {}
    for row in rows:
        try:
            dt = datetime.strptime(str(row["fecha"]), "%Y-%m-%d")
        except ValueError:
            continue
        key = dt.strftime("%Y%m")
        month_names = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
        month_name = f"{month_names[dt.month - 1].capitalize()} {dt.year}"
        entry = months.setdefault(key, {"year": dt.year, "month": dt.month, "name": month_name, "days": {}, "pct": 0.0, "total": 0.0})
        total = float(row["total"] or 0)
        # Una cuota solo cuenta como aplicada en el histórico si hubo dinero
        # realmente acreditado. Si el total del día fue 0,00 USDT, el porcentaje
        # mostrado debe ser 0,00%, aunque la cuota seleccionada haya sido 0,25%.
        pct = float(row["cuota"] or 0) * 100.0 if total > 0 else 0.0
        entry["days"][dt.day] = {"date": dt.strftime("%Y-%m-%d"), "pct": pct, "total": total, "investments": int(row["inversiones"] or 0)}
        entry["pct"] += pct
        entry["total"] += total
    # El calendario inicial siempre abre el mes actual, aunque todavía no tenga pagos.
    try:
        current_dt = datetime.strptime(local_today_str(), "%Y-%m-%d")
        current_key = current_dt.strftime("%Y%m")
        month_names = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
        months.setdefault(current_key, {
            "year": current_dt.year,
            "month": current_dt.month,
            "name": f"{month_names[current_dt.month - 1].capitalize()} {current_dt.year}",
            "days": {}, "pct": 0.0, "total": 0.0,
        })
    except Exception:
        pass
    return months


def _monthly_calendar_markup(month_key, month_data, all_month_keys, user_id, highlighted_day=None, detail_day=None, scrolling_label=None):
    year, month = month_data["year"], month_data["month"]
    rows = [[_inline_button_with_style(
        month_data["name"].upper(), callback_data="monthly_noop", style="primary"
    )]]
    # Calendario laboral: únicamente lunes a viernes, en cinco columnas.
    rows.append([InlineKeyboardButton(label, callback_data="monthly_noop")
                 for label in ("Lun", "Mar", "Mié", "Jue", "Vie")])
    for week in calendar.monthcalendar(year, month):
        row = []
        # calendar.monthcalendar ya ordena de lunes a domingo; se omiten sábado y domingo.
        for weekday, day in enumerate(week[:5]):
            if day == 0:
                row.append(InlineKeyboardButton("　", callback_data="monthly_noop"))
                continue
            callback = f"monthly_info_{year:04d}{month:02d}{day:02d}"
            info = month_data["days"].get(day)
            if day == detail_day and info:
                # En la segunda pulsación se muestra solamente el importe.
                label = scrolling_label if scrolling_label is not None else f"{money(info['total'])} USDT"
                style = "danger"
            elif day == highlighted_day and info:
                # En la primera pulsación se muestra solamente el porcentaje.
                label = f"{float(info['pct']):.2f}".replace(".", ",") + "%"
                style = "success"
            else:
                label = str(day)
                style = "primary"
            row.append(_inline_button_with_style(label, callback, style=style))
        # No añadir filas vacías al final del mes.
        if any(day != 0 for day in week[:5]):
            rows.append(row)

    monthly_total = money(month_data["total"])
    monthly_pct = f"{month_data['pct']:.2f}".replace(".", ",")
    rows.append([_inline_button_with_style(
        f"💚 Total del mes: {monthly_pct}% ({monthly_total} USDT)",
        callback_data="monthly_noop", style="success",
    )])

    index = all_month_keys.index(month_key)
    nav = []
    if index < len(all_month_keys) - 1:
        nav.append(InlineKeyboardButton("◀️ Anterior", callback_data=f"monthly_month_{all_month_keys[index + 1]}"))
    if index > 0:
        nav.append(InlineKeyboardButton("Siguiente ▶️", callback_data=f"monthly_month_{all_month_keys[index - 1]}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ Panel" if is_admin(user_id) else "⬅️ Menú", callback_data="admin_home" if is_admin(user_id) else "user_home")])
    return InlineKeyboardMarkup(rows)


async def _scroll_monthly_amount_button(bot, chat_id, message_id, month_key, user_id, amount_label, application, token):
    """Desplaza el importe dentro del botón durante el mismo plazo de 10 segundos."""
    state_key = f"{chat_id}:{message_id}"
    # El espacio entre repeticiones permite que el usuario lea el importe completo.
    text_to_scroll = f"     {amount_label}     "
    position = 0
    try:
        # Desplazamiento más continuo: pasos breves y regulares durante
        # prácticamente los 10 segundos completos de visualización.
        # Telegram redibuja el teclado en cada edición; se evita acelerar más
        # para no provocar parpadeos adicionales ni límites de edición.
        for _ in range(60):
            await asyncio.sleep(0.15)
            active = application.bot_data.get("_monthly_preview_active", {})
            if active.get(state_key) != token:
                return
            rotated = text_to_scroll[position:] + text_to_scroll[:position]
            position = (position + 1) % len(text_to_scroll)
            months = _monthly_rows_by_month()
            month_data = months.get(month_key)
            if not month_data:
                return
            # Se vuelve a dibujar el calendario conservando el día en estado de importe.
            try:
                date_value = datetime.strptime(month_key, "%Y%m")
                # El día seleccionado se guarda mientras dura la vista del importe.
                selected = application.bot_data.get("_monthly_amount_day", {}).get(state_key)
                if not selected:
                    return
                day = int(selected[-2:])
                markup = _monthly_calendar_markup(
                    month_key, month_data, sorted(months.keys()), user_id,
                    detail_day=day, scrolling_label=rotated,
                )
                await bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=markup
                )
            except Exception as exc:
                # Si Telegram rechaza una edición repetida, el temporizador de
                # restauración sigue activo y devolverá el botón a su estado normal.
                if "Message is not modified" not in str(exc):
                    print(f"⚠️ No se pudo desplazar el importe mensual: {exc}")
    except Exception as exc:
        print(f"⚠️ Error en el desplazamiento del importe mensual: {exc}")


async def _restore_monthly_day_button(bot, chat_id, message_id, month_key, user_id, application=None, token=None):
    await asyncio.sleep(10)
    state = (application.bot_data.get("_monthly_preview_active", {}) if application else {})
    state_key = f"{chat_id}:{message_id}"
    if token is not None and state.get(state_key) != token:
        return
    state.pop(state_key, None)
    if application:
        application.bot_data.setdefault("_monthly_day_selection", {}).pop(state_key, None)
        application.bot_data.setdefault("_monthly_amount_day", {}).pop(state_key, None)
    try:
        months = _monthly_rows_by_month()
        month_data = months.get(month_key)
        if month_data:
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message_id,
                reply_markup=_monthly_calendar_markup(month_key, month_data, sorted(months.keys()), user_id)
            )
    except Exception as exc:
        print(f"⚠️ No se pudo restaurar el botón del calendario mensual: {exc}")


async def show_monthly_calendar(query, user_id, year, month):
    months = _monthly_rows_by_month()
    month_key = f"{year:04d}{month:02d}"
    if month_key not in months:
        await query.answer("No hay pagos registrados en ese mes.", show_alert=True)
        return
    item = months[month_key]
    pct_total = f"{item['pct']:.2f}%".replace(".", ",")
    text = (
        "📅 *HISTÓRICO DE CUOTAS MENSUALES*\n\n"
        f"🗓️ *{item['name']}*\n"
        "Se muestran los días laborables (lunes a viernes). Toca un día para ver la cuota y vuelve a tocarlo para ver el importe.\n\n"
        f"Σ Total de porcentajes del mes: *{pct_total}*\n"
        f"💰 Total pagado del mes: *{money(item['total'])} USDT*"
    )
    await query.edit_message_text(
        text,
        parse_mode="Markdown",
        reply_markup=_monthly_calendar_markup(month_key, item, sorted(months.keys()), user_id),
    )


async def send_monthly_quotas(message, user_id):
    if not is_admin(user_id) and not get_user(user_id):
        await message.reply_text("Primero debes completar tu registro.")
        return
    months = _monthly_rows_by_month()
    if not months:
        await message.reply_text(
            "📅 Aún no hay cuotas diarias registradas.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Volver", callback_data="admin_home" if is_admin(user_id) else "user_home")]]),
        )
        return
    month_key = sorted(months.keys())[-1]
    item = months[month_key]
    pct_total = f"{item['pct']:.2f}%".replace(".", ",")
    text = (
        "📅 *HISTÓRICO DE CUOTAS MENSUALES*\n\n"
        f"🗓️ *{item['name']}*\n"
        "Se muestran los días laborables (lunes a viernes). Toca un día para ver la cuota y vuelve a tocarlo para ver el importe.\n\n"
        f"Σ Total de porcentajes del mes: *{pct_total}*\n"
        f"💰 Total pagado del mes: *{money(item['total'])} USDT*"
    )
    await message.reply_text(
        text,
        parse_mode="Markdown",
        reply_markup=_monthly_calendar_markup(month_key, item, sorted(months.keys()), user_id),
    )


async def handle_text_panel_action(update, context, action):
    if action == "admin_sustainability":
        class _SustainabilityTextQuery:
            def __init__(self, message, user): self.message=message; self.from_user=user
            async def edit_message_text(self, *args, **kwargs): return await update.message.reply_text(*args, **kwargs)
            async def answer(self, *args, **kwargs): return None
        await show_sustainability_panel(_SustainabilityTextQuery(update.message, update.effective_user))
        return
    # Los botones inferiores del administrador muestran el mismo resumen
    # general que sus respectivos botones inline.
    if action == "admin_users":
        conn = db()
        count = conn.execute("SELECT COUNT(*) c FROM usuarios").fetchone()["c"]
        with_deposit = conn.execute("SELECT COUNT(*) c FROM usuarios WHERE total_depositado > 0").fetchone()["c"]
        total = conn.execute("SELECT COALESCE(SUM(total_depositado),0) s FROM usuarios").fetchone()["s"]
        balance = conn.execute("SELECT COALESCE(SUM(saldo),0) s FROM usuarios").fetchone()["s"]
        invested = conn.execute("SELECT COALESCE(SUM(invertido),0) s FROM usuarios").fetchone()["s"]
        earnings = conn.execute("SELECT COALESCE(SUM(ganancias),0) s FROM usuarios").fetchone()["s"]
        withdrawn = conn.execute("SELECT COALESCE(SUM(total_retirado),0) s FROM usuarios").fetchone()["s"]
        conn.close()
        await update.message.reply_text(
            "👥 *RESUMEN DE USUARIOS*\n\n"
            f"👤 Usuarios registrados: *{count}*\n"
            f"💰 Usuarios que han depositado: *{with_deposit}*\n\n"
            f"📥 Total depositado: *{money(total)} USDT*\n"
            f"💵 Saldo disponible: *{money(balance)} USDT*\n"
            f"📈 Capital invertido: *{money(invested)} USDT*\n"
            f"🎁 Ganancias acumuladas: *{money(earnings)} USDT*\n"
            f"💸 Total retirado: *{money(withdrawn)} USDT*",
            parse_mode="Markdown", reply_markup=admin_keyboard()
        )
        return

    if action == "admin_deposits":
        conn = db()
        total_count = conn.execute("SELECT COUNT(*) c FROM depositos").fetchone()["c"]
        ac, aa = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM depositos WHERE estado='aprobado'").fetchone()
        pc, pa = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM depositos WHERE estado='pendiente'").fetchone()
        rc, ra = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM depositos WHERE estado='rechazado'").fetchone()
        conn.close()
        await update.message.reply_text(
            "📥 *RESUMEN DE DEPÓSITOS*\n\n"
            f"📊 Total de solicitudes: *{total_count}*\n"
            f"✅ Aprobados: *{ac}* — *{money(aa)} USDT*\n"
            f"⏳ Pendientes: *{pc}* — *{money(pa)} USDT*\n"
            f"❌ Rechazados: *{rc}* — *{money(ra)} USDT*",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📊 Histórico / Estadística Excel", callback_data="admin_deposits_excel")],
                [InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]
            ])
        )
        return

    if action == "admin_withdrawals":
        conn = db()
        total_count = conn.execute("SELECT COUNT(*) c FROM retiros").fetchone()["c"]
        pc, pa = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM retiros WHERE estado='pendiente'").fetchone()
        ac, aa = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM retiros WHERE estado='aprobado'").fetchone()
        rc, ra = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(monto),0) s FROM retiros WHERE estado='rechazado'").fetchone()
        conn.close()
        await update.message.reply_text(
            "📤 *RESUMEN DE RETIROS*\n\n"
            f"📊 Total de solicitudes: *{total_count}*\n"
            f"⏳ Pendientes: *{pc}* — *{money(pa)} USDT*\n"
            f"✅ Aprobados: *{ac}* — *{money(aa)} USDT*\n"
            f"❌ Rechazados: *{rc}* — *{money(ra)} USDT*\n"
            f"💸 Total retirado aprobado: *{money(aa)} USDT*",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]])
        )
        return

    if action == "admin_investments":
        conn = db()
        active_count = conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]
        active_capital = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]
        total_capital = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones").fetchone()["s"]
        profit = conn.execute("SELECT COALESCE(SUM(ganancia_acumulada),0) s FROM inversiones").fetchone()["s"]
        finished = conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='finalizada'").fetchone()["c"]
        conn.close()
        await update.message.reply_text(
            "📈 *RESUMEN DE INVERSIONES*\n\n"
            f"🟢 Inversiones activas: *{active_count}*\n"
            f"💰 Capital actualmente invertido: *{money(active_capital)} USDT*\n"
            f"📊 Capital invertido histórico: *{money(total_capital)} USDT*\n"
            f"🎁 Ganancias acumuladas: *{money(profit)} USDT*\n"
            f"🏁 Planes finalizados: *{finished}*\n"
            "📅 Rendimiento diario: *variable* según la cuota seleccionada por el administrador.\n"
            "🎯 Objetivo por plan: 200% del capital inicial",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")]])
        )
        return

    if action == "admin_history_general":
        class TQ:
            def __init__(self, message, user): self.message=message; self.from_user=user
        async def _edit(*args, **kwargs): return await update.message.reply_text(*args, **kwargs)
        TQ.edit_message_text = _edit
        TQ.answer = lambda *args, **kwargs: None
        await show_admin_history_menu(TQ(update.message, update.effective_user))
        return


    if action == "admin_backup":
        await send_full_backup(context.bot, "Respaldo solicitado por el administrador")
        await update.message.reply_text("💾 Respaldo completo enviado: `.db` y `.xlsx`.", parse_mode="Markdown", reply_markup=admin_keyboard())
        return

    if action == "admin_status":
        conn = db()
        users = conn.execute("SELECT COUNT(*) c FROM usuarios").fetchone()["c"]
        deposits = conn.execute("SELECT COUNT(*) c FROM depositos WHERE estado='pendiente'").fetchone()["c"]
        withdrawals = conn.execute("SELECT COUNT(*) c FROM retiros WHERE estado='pendiente'").fetchone()["c"]
        investments = conn.execute("SELECT COUNT(*) c FROM inversiones WHERE estado='activa'").fetchone()["c"]
        conn.close()
        await update.message.reply_text(
            "📊 *ESTADO DEL SISTEMA*\n\n"
            f"👥 Usuarios: *{users}*\n"
            f"📥 Depósitos pendientes: *{deposits}*\n"
            f"📤 Retiros pendientes: *{withdrawals}*\n"
            f"📈 Inversiones activas: *{investments}*\n"
            "📊 Rendimiento diario: *variable*\n"
            f"🛠️ Mantenimiento: *{'ACTIVO' if is_maintenance() else 'INACTIVO'}*",
            parse_mode="Markdown", reply_markup=admin_keyboard()
        )
        return

    if action == "admin_profit":
        buttons=[]; row_buttons=[]
        for rate in DAILY_QUOTA_OPTIONS:
            row_buttons.append(InlineKeyboardButton(DAILY_QUOTA_LABELS[rate], callback_data=f"calcquota_{int(round(rate*100)):02d}"))
            if len(row_buttons) == 3:
                buttons.append(row_buttons); row_buttons=[]
        if row_buttons:
            buttons.append(row_buttons)
        buttons.append([InlineKeyboardButton("⬅️ Panel", callback_data="admin_home")])
        await update.message.reply_text(
            "💰 *PAGO DIARIO — CONSULTA*\n\n"
            "Selecciona la cuota que deseas utilizar únicamente para calcular cuánto correspondería pagar hoy sobre todo el capital invertido.\n\n"
            "ℹ️ Esta opción es *solo informativa*: no acredita fondos, no modifica saldos y no envía imágenes.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))
        return

    if action == "admin_quotas":
        class _QuotaTextQuery:
            def __init__(self, message, user): self.message=message; self.from_user=user
            async def edit_message_text(self, *args, **kwargs): return await update.message.reply_text(*args, **kwargs)
            async def answer(self, *args, **kwargs): return None
        await show_daily_quotas(_QuotaTextQuery(update.message, update.effective_user))
        return

    if action == "monthly_quotas":
        await send_monthly_quotas(update.message, update.effective_user.id)
        return

    if action == "admin_restore":
        context.user_data["await_restore_db"] = True
        await update.message.reply_text("♻️ *RESTAURAR RESPALDO*\n\nEnvía ahora el archivo `.db` de respaldo. Primero se creará un respaldo de seguridad de la base actual.\n\n/cancelar para cancelar.", parse_mode="Markdown", reply_markup=admin_keyboard())
        return

    if action == "admin_lock":
        if is_maintenance():
            await update.message.reply_text("🔒 El bot ya está bloqueado.", reply_markup=admin_keyboard()); return
        # El respaldo se crea ANTES de activar el mantenimiento, para conservar
        # exactamente el estado al momento de bloquear. Si falla, no se bloquea.
        try:
            await create_and_send_lock_backup(context.application)
        except Exception as e:
            await update.message.reply_text(
                f"❌ *NO SE PUDO CREAR EL RESPALDO*\n\nEl bot NO fue bloqueado para evitar riesgos.\n\nError: `{e}`",
                parse_mode="Markdown", reply_markup=admin_keyboard()
            )
            return
        set_maintenance(True)
        sent=failed=0
        conn=db(); rows=conn.execute("SELECT telegram_id FROM usuarios WHERE telegram_id != ?",(ADMIN_TELEGRAM_ID,)).fetchall(); conn.close()
        for row in rows:
            try:
                if await send_image_to_user(context.bot, row["telegram_id"], LOCK_IMAGE):
                    sent += 1
                else:
                    failed += 1
            except Exception as e: failed+=1; print(e)
        await update.message.reply_text(
            f"🔒 *BOT BLOQUEADO*\n\n"
            "💾 Se creó y envió automáticamente el respaldo del momento del bloqueo.\n"
            f"\nUsuarios notificados: {sent}\nNo enviados: {failed}\n\n"
            "Al pulsar *Desbloquear bot* se te pedirá restaurar este respaldo.",
            parse_mode="Markdown", reply_markup=admin_keyboard()
        )
        return

    if action == "admin_unlock":
        if not is_maintenance():
            await update.message.reply_text("🔓 El bot ya está desbloqueado.", reply_markup=admin_keyboard()); return
        lock_path = get_system_value("lock_backup_db", "")
        if lock_path:
            await update.message.reply_text(
                "🔓 *DESBLOQUEAR BOT*\n\n"
                "Antes de desbloquear, debes decidir qué hacer con el respaldo creado al bloquear.\n\n"
                "♻️ *Restaurar respaldo del bloqueo*: vuelve la base exactamente al estado que tenía cuando bloqueaste el bot.\n\n"
                "⚠️ Esto descartará los cambios realizados después del bloqueo.\n\n"
                "🔓 *Desbloquear sin restaurar*: conserva los cambios realizados durante el bloqueo.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("♻️ Restaurar respaldo del bloqueo", callback_data="admin_unlock_restore")],
                    [InlineKeyboardButton("🔓 Desbloquear sin restaurar", callback_data="admin_unlock_no_restore")],
                    [InlineKeyboardButton("⬅️ Cancelar", callback_data="admin_home")],
                ])
            )
        else:
            await update.message.reply_text(
                "⚠️ No se encontró el respaldo local del último bloqueo.\n\n"
                "Puedes desbloquear sin restaurar o cancelar y usar ♻️ Restaurar respaldo para subir el `.db` que recibiste.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔓 Desbloquear sin restaurar", callback_data="admin_unlock_no_restore")],
                    [InlineKeyboardButton("⬅️ Cancelar", callback_data="admin_home")],
                ])
            )
        return

    if action == "admin_broadcast":
        context.user_data["admin_broadcast"] = True
        await update.message.reply_text(
            "📢 *ENVIAR MENSAJE A TODOS*\n\n"
            "Escribe ahora el mensaje que quieres enviar a todos los usuarios registrados.\n\n"
            "Puedes cancelar usando el botón ❌ Cancelar.",
            parse_mode="Markdown", reply_markup=admin_keyboard()
        )
        return

    # Acciones de usuario: nunca se ejecutan para el administrador.
    if is_admin(update.effective_user.id):
        await send_admin_menu(update.effective_chat.id, context, "👑 *PANEL DE ADMINISTRACIÓN*\n\nEste usuario tiene acceso exclusivamente al panel administrativo.")
        return

    class FakeQuery:
        def __init__(self, message, user):
            self.message = message
            self.from_user = user
        async def edit_message_text(self, *args, **kwargs):
            return await update.message.reply_text(*args, **kwargs)
        async def answer(self, *args, **kwargs):
            return None
    fake = FakeQuery(update.message, update.effective_user)
    if action == "user_account": await show_account(fake)
    elif action == "user_guide": await send_user_guide(update.effective_chat.id, context, registration_button=False)
    elif action == "user_history_investments": await show_user_investment_history(fake)
    elif action == "user_invest": await show_investments(fake)
    elif action == "user_plans": await show_plans(fake)
    elif action == "user_invest_available": await show_available_plans(fake)
    elif action == "user_referrals": await show_referrals(fake, context)
    elif action == "user_history": await show_history(fake)
    elif action == "user_history_referrals": await show_user_referral_bonus_history(fake)
    elif action == "user_info": await show_info(fake)
    elif action == "user_reinvest": await show_reinvest(fake)
    elif action == "user_daily_gains": await show_user_daily_gains(fake)
    elif action == "user_support": await show_support(fake, context)


async def finish_withdraw_manual(update, context, address):
    # Esta es la implementación efectiva del flujo de retiro.
    # La notificación al administrador siempre incluye comisión y neto.
    user_id = update.effective_user.id
    amount = float(context.user_data.get("withdraw_amount", 0))
    if amount < MIN_WITHDRAWAL:
        context.user_data["manual_flow"] = "withdraw_amount"
        await update.message.reply_text(f"⚠️ El retiro mínimo es de *{money(MIN_WITHDRAWAL)} USDT*.", parse_mode="Markdown")
        return
    can_withdraw, remaining = withdrawal_wait_info(user_id)
    if not can_withdraw:
        context.user_data.clear()
        await update.message.reply_text(
            "⏳ *RETIRO SEMANAL*\n\n"
            f"Ya realizaste una solicitud de retiro.\nPodrás solicitar otro en aproximadamente *{withdrawal_wait_text(remaining)}*.",
            parse_mode="Markdown"
        )
        return
    if len(address) < 20:
        context.user_data["manual_flow"] = "withdraw_address"
        await update.message.reply_text("⚠️ La dirección parece inválida. Envíala nuevamente.")
        return
    conn = db()
    row = conn.execute("SELECT saldo, ganancias_disponibles FROM usuarios WHERE telegram_id=?", (user_id,)).fetchone()
    if not row or float(row["ganancias_disponibles"]) < amount:
        conn.close()
        await update.message.reply_text(f"⚠️ Solo puedes retirar ganancias disponibles: {money(float(row['ganancias_disponibles']) if row else 0)} USDT.")
        return
    conn.execute("UPDATE usuarios SET saldo=saldo-?, ganancias_disponibles=ganancias_disponibles-? WHERE telegram_id=?", (amount,amount,user_id))
    cur = conn.execute("INSERT INTO retiros (telegram_id,monto,direccion,estado,fecha) VALUES (?,?,?,'pendiente',?)", (user_id,amount,address,now_iso()))
    wid = cur.lastrowid
    conn.commit()
    conn.close()
    add_movement(user_id,"retiro_pendiente",amount,f"Retiro #{wid} enviado para revisión")
    await update.message.reply_text(
        "⏳ *RETIRO SOLICITADO*\n\n"
        f"ID: `{wid}`\nMonto: *{money(amount)} USDT*\nRed: *TRC20*\nDirección: `{address}`\n\n"
        "El administrador revisará y procesará la solicitud.", parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menú Principal", callback_data="user_home")]])
    )
    withdrawal_buttons = []
    if admin_wallet_url():
        withdrawal_buttons.append([InlineKeyboardButton("💼 Abrir mi wallet", url=admin_wallet_url())])
    withdrawal_buttons.append([InlineKeyboardButton("✅ Aprobar", callback_data=f"wd_approve_{wid}"), InlineKeyboardButton("❌ Rechazar", callback_data=f"wd_reject_{wid}")])
    kb=InlineKeyboardMarkup(withdrawal_buttons)
    fee = round(amount * WITHDRAWAL_FEE_RATE, 2)
    net = round(amount - fee, 2)
    try:
        await context.bot.send_message(
            chat_id=ADMIN_TELEGRAM_ID,
            text=(
                "📤 *NUEVO RETIRO PENDIENTE*\n\n"
                f"ID: `{user_id}`\n"
                f"Usuario: @{(update.effective_user.username or '-').lstrip('@')}\n"
                f"Monto solicitado: *{money(amount)} USDT*\n"
                f"📉 Comisión de retiro (3%): *{money(fee)} USDT*\n"
                f"💵 Neto a enviar al usuario: *{money(net)} USDT*\n"
                f"Dirección TRC20:\n`{address}`"
            ),
            parse_mode="Markdown",
            reply_markup=kb
        )
    except Exception as e:
        print(f"Error notificando retiro: {e}")
    context.user_data.clear()

# =========================================================
# RESPALDO EXCEL AUTOMÁTICO
# =========================================================

def create_excel_backup():
    """Crea el respaldo Excel con los datos de registro al principio de cada hoja de datos."""
    conn = db()
    wb = Workbook()
    wb.remove(wb.active)
    tables = ["usuarios", "depositos", "retiros", "inversiones", "movimientos", "referidos", "pagos_diarios"]
    identity_headers = ["Nombre", "Nombre de usuario", "ID Telegram", "Teléfono", "Correo"]

    # Para cada tabla obtenemos las columnas reales de SQLite y conservamos todos
    # sus datos originales después de las cinco columnas de identidad.
    for table in tables:
        ws = wb.create_sheet(table[:31])
        columns = [d[1] for d in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()

        # En tablas con telegram_id, esa es la persona de la fila. En referidos,
        # usamos referido_id como la persona principal de la fila. pagos_diarios
        # no pertenece a un usuario, por lo que las cinco columnas quedan vacías.
        identity_mode = "telegram_id" if "telegram_id" in columns else ("referido_id" if table == "referidos" else None)
        data_columns = [c for c in columns if c != "telegram_id"]
        # Evitamos duplicar referido_id en la zona de datos cuando ya se utilizó
        # como ID Telegram de identidad; referidor_id y el resto se conservan.
        if table == "referidos":
            data_columns = [c for c in columns if c != "referido_id"]

        ordered = identity_headers + data_columns
        ws.append(ordered)

        for row in rows:
            telegram_id = row[identity_mode] if identity_mode else None
            identity = {"Nombre": "", "Nombre de usuario": "", "ID Telegram": telegram_id or "", "Teléfono": "", "Correo": ""}
            if telegram_id:
                u = conn.execute(
                    "SELECT nombre, username, telefono, email FROM usuarios WHERE telegram_id=?",
                    (telegram_id,)
                ).fetchone()
                if u:
                    identity["Nombre"] = u["nombre"] or ""
                    identity["Nombre de usuario"] = (f"@{u['username']}" if u["username"] else "")
                    identity["Teléfono"] = u["telefono"] or ""
                    identity["Correo"] = u["email"] or ""

            values = [identity[h] for h in identity_headers]
            values.extend(row[c] for c in data_columns)
            ws.append(values)

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for col_cells in ws.columns:
            max_len = max([len(str(c.value or "")) for c in list(col_cells)[:200]] + [12])
            ws.column_dimensions[col_cells[0].column_letter].width = min(max_len + 2, 40)

    ws = wb.create_sheet("resumen")
    active = conn.execute("SELECT COALESCE(SUM(capital),0) s FROM inversiones WHERE estado='activa'").fetchone()["s"]
    daily = float(active) * get_current_quota_decimal()
    ws.append(["Indicador", "Valor"])
    ws.append(["Fecha UTC", now_iso()])
    ws.append(["Cuota diaria actual", get_current_quota_decimal() if get_current_quota_decimal() else "Sin seleccionar"])
    ws.append(["Capital activo invertido (USDT)", float(active)])
    ws.append(["Pago diario estimado con cuota actual (USDT)", daily])
    ws.append(["Ganancias disponibles para retiro (USDT)", float(conn.execute("SELECT COALESCE(SUM(ganancias_disponibles),0) s FROM usuarios").fetchone()["s"])])
    conn.close()
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output

async def send_excel_backup(bot, reason="Respaldo automático"):
    filename = f"respaldo_inversion_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}.xlsx"
    output = create_excel_backup()
    await bot.send_document(
        chat_id=ADMIN_TELEGRAM_ID,
        document=InputFile(output, filename=filename),
        caption=f"💾 {reason}\n📊 Respaldo Excel completo (.xlsx)."
    )

async def send_db_backup(bot, reason="Respaldo de base de datos", filename=None):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    filename = filename or f"database_backup_{stamp}.db"
    path = os.path.join(BACKUP_DIR, filename)
    conn = db()
    try:
        backup_conn = sqlite3.connect(path)
        conn.backup(backup_conn)
        backup_conn.close()
    finally:
        conn.close()
    with open(path, "rb") as f:
        data = f.read()
    stream = BytesIO(data)
    stream.name = filename
    await bot.send_document(
        chat_id=ADMIN_TELEGRAM_ID,
        document=InputFile(stream, filename=filename),
        caption=f"💾 {reason}\n🗄️ Base SQLite completa (.db) para restauración."
    )
    return path


async def send_full_backup(bot, reason="Respaldo solicitado", db_filename=None):
    # SIEMPRE se envían DOS archivos independientes: primero .db y luego .xlsx.
    db_path = await send_db_backup(bot, reason + " — base SQLite .db", filename=db_filename)
    await send_excel_backup(bot, reason + " — Excel .xlsx")
    return db_path


async def backup_after_accreditation(application, source):
    try:
        await send_full_backup(
            application.bot,
            f"Respaldo posterior a la acreditación {source}"
        )
        print(f"💾 Respaldo posterior a acreditación enviado al administrador ({source}).")
    except Exception as e:
        print(f"❌ Error enviando respaldo posterior a acreditación ({source}): {e}")


async def create_and_send_lock_backup(application):
    """Crea y envía el respaldo EXACTO del estado anterior al bloqueo.
    El .db se conserva localmente con un nombre estable para poder restaurarlo
    desde el botón Desbloquear Bot.
    """
    os.makedirs(BACKUP_DIR, exist_ok=True)
    filename = "lock_backup.db"
    path = await send_db_backup(
        application.bot,
        "Respaldo automático creado al bloquear el bot — base SQLite .db",
        filename=filename
    )
    await send_excel_backup(
        application.bot,
        "Respaldo automático creado al bloquear el bot — Excel .xlsx"
    )
    set_system_value("lock_backup_db", path)
    set_system_value("lock_backup_created_at", now_iso())
    return path


async def restore_lock_backup(application):
    path = get_system_value("lock_backup_db", "")
    if not path:
        raise FileNotFoundError("No existe un respaldo asociado al último bloqueo.")
    if not os.path.exists(path):
        raise FileNotFoundError("El respaldo del bloqueo ya no está disponible en el servidor. Puedes usar ♻️ Restaurar respaldo para subir el archivo .db que recibiste.")

    temp = os.path.join(BACKUP_DIR, "lock_restore_temp.db")
    shutil.copy2(path, temp)
    try:
        test = sqlite3.connect(temp)
        integrity = test.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        test.close()
        required = {"usuarios", "depositos", "retiros", "inversiones", "movimientos", "referidos"}
        if integrity != "ok" or not required.issubset(tables):
            raise ValueError("El respaldo del bloqueo no es una base válida del sistema.")

        # Restaurar directamente el respaldo creado al momento de bloquear.
        # No se crea otro respaldo aquí: el respaldo del bloqueo es el punto
        # exacto al que el administrador decidió volver.
        conn = db(); conn.close()
        shutil.copy2(temp, DB_FILE)
        init_db()
        return True
    finally:
        try:
            os.remove(temp)
        except OSError:
            pass


async def automatic_profit_loop(application):
    """Respaldo automático diario: a las 18:00 acredita la cuota mínima si aún no se pagó hoy."""
    AUTO_QUOTA_RATE = min(DAILY_QUOTA_OPTIONS) / 100.0  # 0,25%
    while True:
        try:
            tz = ZoneInfo(PROFIT_TIMEZONE)
        except Exception:
            print(f"⚠️ Zona horaria inválida: {PROFIT_TIMEZONE}. Se usará UTC.")
            tz = timezone.utc
        try:
            now = datetime.now(tz)
            # Solo se acredita de lunes a viernes y nunca antes de las 18:00.
            if now.weekday() < 5 and (now.hour, now.minute) >= (18, 0):
                processed, total, credited, already, details_or_status = process_daily_quota(AUTO_QUOTA_RATE)
                if not already and details_or_status != "weekend":
                    set_current_quota(AUTO_QUOTA_RATE)
                    notified = await send_daily_quota_notifications(
                        application, credited, AUTO_QUOTA_RATE, details_or_status
                    ) if credited else 0
                    # Respaldo independiente de la acreditación automática de las 18:00.
                    await backup_after_accreditation(application, "automática de las 18:00")
                    print(
                        f"🤖 Acreditación automática 18:00: cuota {quota_label(AUTO_QUOTA_RATE)}, "
                        f"inversiones={processed}, total={total:.2f}, usuarios={notified}"
                    )
        except Exception as e:
            print(f"❌ Error en acreditación automática de las 18:00: {e}")
        # Revisa periódicamente para cubrir también reinicios del bot después de las 18:00.
        await asyncio.sleep(30)


async def automatic_backup_loop(application):
    while True:
        try:
            tz = ZoneInfo(BACKUP_TIMEZONE)
        except Exception:
            print(f"⚠️ Zona horaria inválida: {BACKUP_TIMEZONE}. Se usará UTC.")
            tz = timezone.utc
        now = datetime.now(tz)
        try:
            hour, minute = [int(x) for x in BACKUP_TIME.split(":", 1)]
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError("Hora de respaldo fuera de rango")
        except Exception:
            hour, minute = 8, 0
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        wait_seconds = max(1, (target - now).total_seconds())
        print(f"💾 Próximo respaldo automático: {target.isoformat()}")
        await asyncio.sleep(wait_seconds)
        try:
            await send_full_backup(application.bot, "Respaldo automático diario")
            await send_admin_menu(ADMIN_TELEGRAM_ID, application, "✅ *RESPALDO AUTOMÁTICO ENVIADO*\\n\\nPanel administrativo:")
        except Exception as e:
            print(f"❌ Error en respaldo automático: {e}")


# =========================================================
# COMANDOS ADMIN
# =========================================================

async def manual_deposit_photo(update, context):
    if not private_only(update):
        return
    if is_admin(update.effective_user.id) and context.user_data.get("withdraw_admin_action") == "approve_photo":
        wid=int(context.user_data.get("withdraw_admin_id",0)); msg=context.user_data.get("withdraw_admin_message",""); photo=update.message.photo[-1].file_id
        conn=db(); row=conn.execute("SELECT * FROM retiros WHERE id=? AND estado='pendiente'",(wid,)).fetchone()
        if not row: conn.close(); context.user_data.clear(); await update.message.reply_text("⚠️ Retiro no disponible.",reply_markup=admin_keyboard()); return
        conn.execute("UPDATE retiros SET estado='aprobado',fecha_revision=?,revisado_por=? WHERE id=?",(now_iso(),update.effective_user.id,wid)); conn.execute("UPDATE usuarios SET total_retirado=total_retirado+? WHERE telegram_id=?",(row['monto'],row['telegram_id'])); conn.commit(); conn.close(); add_movement(row['telegram_id'],'retiro',row['monto'],f'Retiro #{wid} aprobado')
        context.user_data.clear(); await update.message.reply_text(f"✅ Retiro #{wid} aprobado y comprobante enviado.\n\nMonto solicitado: {money(row['monto'])} USDT\nComisión (3%): {money(round(float(row['monto']) * WITHDRAWAL_FEE_RATE, 2))} USDT\nNeto enviado: {money(round(float(row['monto']) - round(float(row['monto']) * WITHDRAWAL_FEE_RATE, 2), 2))} USDT",reply_markup=admin_keyboard())
        try:
            fee = round(float(row["monto"]) * WITHDRAWAL_FEE_RATE, 2)
            net = round(float(row["monto"]) - fee, 2)
            await context.bot.send_message(chat_id=row['telegram_id'],text=f"✅ *RETIRO APROBADO*\n\nSolicitud #{wid}.\nMonto solicitado: *{money(row['monto'])} USDT*\nComisión (3%): *{money(fee)} USDT*\nNeto enviado: *{money(net)} USDT*\n\n{msg}",parse_mode="Markdown")
            await context.bot.send_photo(chat_id=row['telegram_id'],photo=photo,caption=f"📸 Comprobante del retiro #{wid}")
            await send_image_to_user(context.bot, row['telegram_id'], WITHDRAW_SENT_IMAGE)
            # Publicar solo después de enviar al usuario el comprobante fotográfico.
            if WITHDRAWAL_CHANNEL_ID:
                try:
                    fee = round(float(row["monto"]) * WITHDRAWAL_FEE_RATE, 2)
                    net = round(float(row["monto"]) - fee, 2)
                    await context.bot.send_message(
                        chat_id=WITHDRAWAL_CHANNEL_ID,
                        text=(
                            "✅ NUEVO RETIRO ENVIADO\n\n"
                            f"🧾 Solicitud: #{wid}\n"
                            f"💰 Monto solicitado: {money(row['monto'])} USDT\n"
                            f"📉 Comisión: {money(fee)} USDT\n"
                            f"💵 Neto enviado: {money(net)} USDT\n"
                            "📸 Comprobante enviado al usuario."
                        )
                    )
                except Exception as channel_error:
                    print(f"Error publicando retiro en el canal: {channel_error}")
        except Exception as e: print(e)
        return
    if context.user_data.get("manual_flow") != "deposit_photo":
        return
    photo = update.message.photo[-1]
    context.user_data["deposit_photo"] = photo.file_id
    await finish_deposit(update, context)


async def backup_command(update, context):
    if not private_only(update) or not is_admin(update.effective_user.id):
        return
    try:
        await send_full_backup(context.bot,"Respaldo solicitado por el administrador")
        await send_admin_menu(ADMIN_TELEGRAM_ID,context,"✅ *RESPALDO COMPLETO CREADO*\n\nSe enviaron `.db` y `.xlsx`.")
    except Exception as e:
        await update.message.reply_text(f"❌ Error creando respaldo: `{e}`",parse_mode="Markdown")


async def cancel_admin_restore(update, context):
    if is_admin(update.effective_user.id):
        cancelled = False
        if context.user_data.pop("await_sustainability_fund", None):
            cancelled = True
        if context.user_data.pop("await_restore_db", None):
            cancelled = True
        if cancelled:
            await update.message.reply_text("❌ Acción cancelada. Ya puedes utilizar cualquier botón del panel.", reply_markup=admin_keyboard())
        else:
            await update.message.reply_text("ℹ️ No hay una captura de fondo o restauración activa para cancelar.", reply_markup=admin_keyboard())

async def restore_database_document(update, context):
    if not private_only(update) or not is_admin(update.effective_user.id) or not context.user_data.get("await_restore_db"):
        return
    doc=update.message.document
    if not doc or not doc.file_name.lower().endswith(".db"):
        await update.message.reply_text("⚠️ Envía un archivo SQLite con extensión `.db`.",parse_mode="Markdown"); return
    os.makedirs(BACKUP_DIR,exist_ok=True); temp=os.path.join(BACKUP_DIR,"restore_temp.db")
    try:
        tgfile=await doc.get_file(); await tgfile.download_to_drive(temp)
        test=sqlite3.connect(temp); test.execute("PRAGMA integrity_check"); tables={r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}; test.close()
        required={"usuarios","depositos","retiros","inversiones","movimientos","referidos"}
        if not required.issubset(tables): raise ValueError("La base no contiene las tablas requeridas del sistema.")
        await send_db_backup(context.bot,"Respaldo de seguridad antes de restaurar")
        context.user_data.pop("await_restore_db",None)
        conn=db(); conn.close()
        shutil.copy2(DB_FILE, os.path.join(BACKUP_DIR,f"before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"))
        shutil.copy2(temp,DB_FILE)
        init_db()
        await update.message.reply_text("✅ *BASE DE DATOS RESTAURADA*\n\nSe conservó un respaldo de seguridad de la base anterior.",parse_mode="Markdown",reply_markup=admin_keyboard())
    except Exception as e:
        await update.message.reply_text(f"❌ No se pudo restaurar la base: `{e}`",parse_mode="Markdown",reply_markup=admin_keyboard())
    finally:
        try: os.remove(temp)
        except OSError: pass

async def weekend_on_command(update, context):
    if not private_only(update) or not is_admin(update.effective_user.id):
        return
    set_system_value("acreditacion_fin_de_semana", "1")
    await update.message.reply_text(
        "🟢 *ACREDITACIÓN DE FIN DE SEMANA ACTIVADA*\n\n"
        "El administrador ha habilitado temporalmente la acreditación manual de ganancias para sábado y domingo.\n\n"
        "📊 Para acreditar, utiliza *📊 Cuotas Diarias* y selecciona la cuota correspondiente.\n"
        "⚠️ La activación no ejecuta ningún pago por sí sola y no modifica la acreditación automática de las 18:00, que continúa siendo de lunes a viernes.",
        parse_mode="Markdown", reply_markup=admin_keyboard()
    )


async def weekend_off_command(update, context):
    if not private_only(update) or not is_admin(update.effective_user.id):
        return
    set_system_value("acreditacion_fin_de_semana", "0")
    await update.message.reply_text(
        "🔴 *ACREDITACIÓN DE FIN DE SEMANA DESACTIVADA*\n\n"
        "El sábado y domingo vuelven a quedar bloqueados para la acreditación manual.\n\n"
        "La configuración ordinaria de lunes a viernes no cambia.",
        parse_mode="Markdown", reply_markup=admin_keyboard()
    )


async def weekend_status_command(update, context):
    if not private_only(update) or not is_admin(update.effective_user.id):
        return
    enabled = get_system_value("acreditacion_fin_de_semana", "0") == "1"
    estado = "🟢 ACTIVADA" if enabled else "🔴 DESACTIVADA"
    await update.message.reply_text(
        "📅 *ACREDITACIÓN DE FIN DE SEMANA*\n\n"
        f"Estado actual: *{estado}*\n\n"
        "Comandos disponibles:\n"
        "• `/fin_de_semana_on` — activar\n"
        "• `/fin_de_semana_off` — desactivar\n"
        "• `/fin_de_semana_estado` — consultar estado\n\n"
        "La activación solo permite la acreditación manual mediante *📊 Cuotas Diarias*. No realiza pagos automáticamente.",
        parse_mode="Markdown", reply_markup=admin_keyboard()
    )


async def status_command(update, context):
    if not private_only(update):
        return

    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ No autorizado.")
        return

    conn = db()
    users = conn.execute("SELECT COUNT(*) AS c FROM usuarios").fetchone()["c"]
    deposits = conn.execute(
        "SELECT COUNT(*) AS c FROM depositos WHERE estado='pendiente'"
    ).fetchone()["c"]
    withdrawals = conn.execute(
        "SELECT COUNT(*) AS c FROM retiros WHERE estado='pendiente'"
    ).fetchone()["c"]
    conn.close()
    weekend_enabled = get_system_value("acreditacion_fin_de_semana", "0") == "1"

    await update.message.reply_text(
        "📊 *ESTADO*\n\n"
        f"Usuarios: *{users}*\n"
        f"Depósitos pendientes: *{deposits}*\n"
        f"Retiros pendientes: *{withdrawals}*\n"
        f"Acreditación fin de semana: *{'ACTIVADA' if weekend_enabled else 'DESACTIVADA'}*",
        parse_mode="Markdown"
    )


# =========================================================
# ERRORES
# =========================================================

async def error_handler(update, context):
    print(f"❌ Error: {context.error}")


# =========================================================
# MAIN
# =========================================================

async def main():
    if not TELEGRAM_TOKEN:
        raise RuntimeError(
            "Falta la variable de entorno TELEGRAM_TOKEN."
        )

    if ADMIN_TELEGRAM_ID == 0:
        raise RuntimeError(
            "Falta la variable de entorno ADMIN_TELEGRAM_ID."
        )

    init_db()
    await start_web_server()

    app = (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .build()
    )

    # Obtener username del bot para construir links de referido.
    try:
        me = await app.bot.get_me()
        app.bot_data["bot_username"] = me.username or ""
        print(f"🤖 Bot: @{me.username}")
    except Exception as e:
        print(f"⚠️ No se pudo obtener username del bot: {e}")
        app.bot_data["bot_username"] = ""

    # -------------------------------
    # /start
    # -------------------------------
    app.add_handler(
        CommandHandler("start", start_command, filters=filters.ChatType.PRIVATE)
    )

    # -------------------------------
    # Admin
    # -------------------------------
    app.add_handler(
        CommandHandler("admin", admin_command, filters=filters.ChatType.PRIVATE)
    )
    app.add_handler(
        CommandHandler("backup", backup_command, filters=filters.ChatType.PRIVATE)
    )
    app.add_handler(
        CommandHandler("status", status_command, filters=filters.ChatType.PRIVATE)
    )
    app.add_handler(CommandHandler("fin_de_semana_on", weekend_on_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("fin_de_semana_off", weekend_off_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("fin_de_semana_estado", weekend_status_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("cancelar", cancel_admin_restore, filters=filters.ChatType.PRIVATE))
    app.add_handler(MessageHandler(filters.Document.ALL & filters.ChatType.PRIVATE, restore_database_document), group=0)

    # -------------------------------
    # Depósitos
    # -------------------------------
    deposit_handler = ConversationHandler(
        entry_points=[
            CommandHandler(
                "depositar",
                start_deposit,
                filters=filters.ChatType.PRIVATE
            )
        ],
        states={
            DEP_AMOUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                    receive_deposit_amount
                )
            ],
            DEP_TX: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                    receive_deposit_tx
                )
            ],
            DEP_PHOTO: [
                MessageHandler(
                    filters.PHOTO & filters.ChatType.PRIVATE,
                    receive_deposit_photo
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                    remind_deposit_photo_required
                ),
            ],
        },
        fallbacks=[
            CommandHandler(
                "cancelar",
                cancel_deposit,
                filters=filters.ChatType.PRIVATE
            )
        ],
        allow_reentry=True,
    )
    app.add_handler(deposit_handler)

    # -------------------------------
    # Retiros
    # -------------------------------
    withdraw_handler = ConversationHandler(
        entry_points=[
            CommandHandler(
                "retirar",
                start_withdraw,
                filters=filters.ChatType.PRIVATE
            )
        ],
        states={
            WITHDRAW_AMOUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                    receive_withdraw_amount
                )
            ],
            WITHDRAW_ADDRESS: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                    receive_withdraw_address
                )
            ],
        },
        fallbacks=[
            CommandHandler(
                "cancelar",
                cancel_withdraw,
                filters=filters.ChatType.PRIVATE
            )
        ],
        allow_reentry=True,
    )
    app.add_handler(withdraw_handler)

    app.add_handler(MessageHandler(filters.PHOTO & filters.ChatType.PRIVATE, manual_deposit_photo))

    # -------------------------------
    # Botones
    # -------------------------------
    app.add_handler(
        CallbackQueryHandler(callback_handler)
    )

    # -------------------------------
    # Texto normal
    # -------------------------------
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
            private_text
        )
    )

    app.add_error_handler(error_handler)

    print("==============================================")
    print("🤖 BOT DE INVERSIÓN INICIADO")
    print(f"👑 ADMIN_TELEGRAM_ID = {ADMIN_TELEGRAM_ID}")
    print(f"💾 DB = {DB_FILE}")
    print(f"💰 Wallet TRC20 configurada = {bool(USDT_TRC20_ADDRESS)}")
    print("🔒 Funciones privadas: SOLO CHAT PRIVADO")
    print("💵 Pago de ganancias: MANUAL Y VARIABLE DESDE EL PANEL DE CUOTAS")
    print("==============================================")

    await app.initialize()
    await app.start()
    await app.updater.start_polling()

    profit_task = asyncio.create_task(automatic_profit_loop(app))
    backup_task = asyncio.create_task(automatic_backup_loop(app))
    try:
        await asyncio.Event().wait()
    finally:
        profit_task.cancel()
        backup_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
