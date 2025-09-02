import os
import tempfile
import asyncio
import secrets
import string
import time
from datetime import datetime, timedelta
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters, CallbackQueryHandler
from flask import Flask
from threading import Thread
import yt_dlp
import re
from keep_alive import start_keep_alive

# Configuración
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", "7620014814"))  # ID del propietario del bot

# Servidor Flask para mantener el bot activo
app = Flask(__name__)

@app.route('/')
def home():
    return "🎬 Bot de Descarga de Videos activo"

def run_web():
    import os
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)

def keep_alive():
    t = Thread(target=run_web)
    t.daemon = True
    t.start()

# Sistema de autenticación
authorized_users = set()  # Usuarios autorizados
access_keys = {}  # Diccionario: {key: {'expires': timestamp, 'duration': seconds, 'used': False}}
user_states = {}  # Estados del usuario

def generate_access_key():
    """Genera una clave de acceso aleatoria"""
    return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))

def parse_duration(duration_str):
    """Convierte texto de duración a segundos"""
    try:
        # Formato: numero + unidad (s/m/h/d)
        # Ejemplos: 30s, 5m, 2h, 1d
        duration_str = duration_str.lower().strip()

        if duration_str.endswith('s'):
            return int(duration_str[:-1])  # segundos
        elif duration_str.endswith('m'):
            return int(duration_str[:-1]) * 60  # minutos
        elif duration_str.endswith('h'):
            return int(duration_str[:-1]) * 3600  # horas
        elif duration_str.endswith('d'):
            return int(duration_str[:-1]) * 86400  # días
        else:
            # Si no tiene unidad, asumir minutos
            return int(duration_str) * 60
    except:
        return None

def is_owner(user_id):
    """Verifica si el usuario es el propietario"""
    return user_id == OWNER_ID

def is_authorized(user_id):
    """Verifica si el usuario está autorizado"""
    if is_owner(user_id):
        return True
    return user_id in authorized_users

def clean_expired_keys():
    """Limpia las claves expiradas"""
    current_time = time.time()
    expired_keys = [key for key, data in access_keys.items() 
                   if current_time > data['expires']]

    for key in expired_keys:
        del access_keys[key]

    return len(expired_keys)

# Decorador para verificar autorización
def require_auth(func):
    """Decorador para verificar que el usuario esté autorizado"""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.message.from_user.id

        if not is_authorized(user_id):
            await update.message.reply_text(
                "🔒 **Acceso denegado**\n\n"
                "Este comando requiere autorización.\n"
                "Usa `/claim [clave]` para obtener acceso."
            )
            return

        return await func(update, context)
    return wrapper

def is_valid_url(url):
    """Verifica si la URL es válida para descarga"""
    url_pattern = re.compile(
        r'^https?://'  # http:// o https://
        r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+[A-Z]{2,6}\.?|'  # dominio
        r'localhost|'  # localhost
        r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'  # IP
        r'(?::\d+)?'  # puerto opcional
        r'(?:/?|[/?]\S+)$', re.IGNORECASE)
    return url_pattern.match(url) is not None

def get_video_info(url):
    """Obtiene información del video sin descargarlo"""
    try:
        # Configuración mejorada para evitar detección como bot
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'extractaudio': False,
            'format': 'best[filesize<50M]',
            'noplaylist': True,
            'age_limit': 21,
            # Headers para parecer un navegador real
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-us,en;q=0.5',
                'Accept-Encoding': 'gzip,deflate',
                'Accept-Charset': 'ISO-8859-1,utf-8;q=0.7,*;q=0.7',
                'Keep-Alive': '115',
                'Connection': 'keep-alive',
            },
            # Configuraciones específicas para YouTube
            'youtube_include_dash_manifest': False,
            'ignoreerrors': True,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

            title = info.get('title', 'Sin título')
            duration = info.get('duration', 0)
            uploader = info.get('uploader', 'Desconocido')
            view_count = info.get('view_count', 0)

            # Formatear duración de manera segura
            if duration and isinstance(duration, (int, float)):
                minutes = int(duration) // 60
                seconds = int(duration) % 60
                duration_str = f"{minutes}:{seconds:02d}"
            else:
                duration_str = "Desconocida"

            # Formatear vistas de manera segura
            if view_count and isinstance(view_count, (int, float)):
                if view_count >= 1000000:
                    views_str = f"{view_count/1000000:.1f}M vistas"
                elif view_count >= 1000:
                    views_str = f"{view_count/1000:.1f}K vistas"
                else:
                    views_str = f"{int(view_count)} vistas"
            else:
                views_str = "Sin datos"

            return {
                'title': title,
                'duration': duration_str,
                'uploader': uploader,
                'views': views_str,
                'original_url': url
            }
    except Exception as e:
        print(f"Error obteniendo info del video: {e}")
        return None

async def download_video(url, quality='best'):
    """Descarga el video y retorna la ruta del archivo"""
    try:
        # Crear directorio temporal
        temp_dir = tempfile.mkdtemp()

        # Configuración mejorada para descargas
        ydl_opts = {
            'format': quality,
            'outtmpl': f'{temp_dir}/%(title)s.%(ext)s',
            'max_filesize': 50 * 1024 * 1024,  # 50MB máximo
            'noplaylist': True,
            'extractaudio': False,
            'age_limit': 21,
            'ignoreerrors': True,
            # Headers mejorados para evitar detección
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-us,en;q=0.5',
                'Accept-Encoding': 'gzip,deflate',
                'Accept-Charset': 'ISO-8859-1,utf-8;q=0.7,*;q=0.7',
                'Keep-Alive': '115',
                'Connection': 'keep-alive',
            },
            # Configuraciones específicas para diferentes plataformas
            'youtube_include_dash_manifest': False,
            'writesubtitles': False,
            'writeautomaticsub': False,
            # Configuración de cookies y autenticación
            'extractor_args': {
                'youtube': {
                    'skip': ['dash', 'hls']
                }
            }
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)

            if os.path.exists(filename):
                return filename
            else:
                return None

    except Exception as e:
        print(f"Error descargando video: {e}")
        return None

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /start del bot"""
    user_id = update.message.from_user.id

    # Debug: mostrar información del usuario
    print(f"DEBUG: Usuario ID recibido: {user_id}")
    print(f"DEBUG: OWNER_ID configurado: {OWNER_ID}")
    print(f"DEBUG: is_owner({user_id}): {is_owner(user_id)}")
    print(f"DEBUG: is_authorized({user_id}): {is_authorized(user_id)}")

    # Limpiar claves expiradas
    clean_expired_keys()

    if not is_authorized(user_id):
        # Usuario no autorizado
        welcome_text = (
            "🔒 *Acceso Restringido* 🔒\n\n"
            "Este bot requiere autorización para su uso.\n\n"
            "📝 **Para obtener acceso:**\n"
            "1. Solicita una clave de acceso al propietario\n"
            "2. Usa el comando `/claim CLAVE`\n"
            "3. ¡Disfruta del bot!\n\n"
            "💡 *Ejemplo:* `/claim ABC123DE`"
        )
    else:
        # Usuario autorizado
        if is_owner(user_id):
            welcome_text = (
                "👑 *Bot de Descarga de Videos - PROPIETARIO* 📱\n\n"
                "¡Hola jefe! Tienes acceso completo al bot.\n\n"
                "🔗 **Plataformas soportadas:**\n"
                "• YouTube • Vimeo • Dailymotion\n"
                "• Twitter/X • Instagram • TikTok\n"
                "• Y muchas más...\n\n"
                "👨‍💼 **Comandos de administración:**\n"
                "• `/genkey [duración]` - Generar clave de acceso\n"
                "• `/delkey [clave]` - Eliminar clave\n"
                "• `/keys` - Ver claves activas\n"
                "• `/users` - Ver usuarios autorizados\n\n"
                "📝 **Uso normal:**\n"
                "1. Envía un enlace del video\n"
                "2. Elige la calidad de descarga\n"
                "3. ¡Recibe tu video!\n\n"
                "⚠️ *Límite:* Videos de máximo 50MB"
            )
        else:
            welcome_text = (
                "🎬 *Bot de Descarga de Videos* 📱\n\n"
                "¡Hola! Tienes acceso autorizado al bot.\n\n"
                "🔗 **Plataformas soportadas:**\n"
                "• YouTube • Vimeo • Dailymotion\n"
                "• Twitter/X • Instagram • TikTok\n"
                "• Y muchas más...\n\n"
                "📝 **Instrucciones:**\n"
                "1. Envía un enlace del video\n"
                "2. Elige la calidad de descarga\n"
                "3. ¡Recibe tu video!\n\n"
                "⚠️ *Límite:* Videos de máximo 50MB\n"
                "💡 *Tip:* Usa `/help` para más información"
            )

    await update.message.reply_text(welcome_text, parse_mode='Markdown')

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /help del bot"""
    help_text = (
        "🆘 *Ayuda - Bot de Descarga*\n\n"
        "**Comandos disponibles:**\n"
        "• `/start` - Mensaje de bienvenida\n"
        "• `/help` - Esta ayuda\n"
        "• `/info [URL]` - Info del video sin descargar\n\n"
        "**Uso básico:**\n"
        "1. Envía cualquier URL de video\n"
        "2. El bot detectará automáticamente el enlace\n"
        "3. Elige la calidad que prefieras\n"
        "4. Espera la descarga\n\n"
        "**Plataformas soportadas:**\n"
        "• YouTube • Vimeo • Dailymotion\n"
        "• Twitter/X • Instagram • TikTok\n"
        "• Facebook • Reddit • Twitch\n"
        "• Y más de 1000 sitios web\n\n"
        "**Limitaciones:**\n"
        "• Tamaño máximo: 50MB\n"
        "• Solo videos públicos\n"
        "• Respeta derechos de autor\n\n"
        "**Ejemplos:**\n"
        "`/info https://youtu.be/dQw4w9WgXcQ`\n"
        "`https://www.youtube.com/watch?v=ejemplo`"
    )

    await update.message.reply_text(help_text, parse_mode='Markdown')

@require_auth
async def info_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /info para obtener información del video"""
    if not context.args:
        await update.message.reply_text(
            "❌ Por favor proporciona una URL.\n"
            "Ejemplo: `/info https://youtu.be/dQw4w9WgXcQ`"
        )
        return

    url = " ".join(context.args)

    if not is_valid_url(url):
        await update.message.reply_text("❌ URL no válida. Verifica el enlace.")
        return

    processing_msg = await update.message.reply_text("🔍 Obteniendo información del video...")

    video_info = get_video_info(url)

    await context.bot.delete_message(
        chat_id=update.effective_chat.id, 
        message_id=processing_msg.message_id
    )

    if video_info:
        info_text = (
            f"📹 *Información del Video*\n\n"
            f"🏷️ **Título:** {video_info['title']}\n"
            f"👤 **Canal:** {video_info['uploader']}\n"
            f"⏱️ **Duración:** {video_info['duration']}\n"
            f"👀 **Vistas:** {video_info['views']}\n\n"
            f"💾 Para descargar, envía el enlace nuevamente"
        )
        await update.message.reply_text(info_text, parse_mode='Markdown')
    else:
        await update.message.reply_text(
            "❌ No pude obtener información de este video.\n"
            "Verifica que el enlace sea válido y el video sea público."
        )

# Comandos de administración
async def genkey_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /genkey para generar claves de acceso (solo propietario)"""
    user_id = update.message.from_user.id

    if not is_owner(user_id):
        await update.message.reply_text("❌ Solo el propietario puede generar claves de acceso.")
        return

    # Limpiar claves expiradas
    clean_expired_keys()

    if not context.args:
        await update.message.reply_text(
            "📝 **Uso:** `/genkey [duración]`\n\n"
            "**Ejemplos de duración:**\n"
            "• `30s` - 30 segundos\n"
            "• `5m` - 5 minutos\n"
            "• `2h` - 2 horas\n"
            "• `7d` - 7 días\n\n"
            "💡 Si no especificas duración, será de 1 hora por defecto."
        )
        return

    duration_str = context.args[0] if context.args else "1h"
    duration_seconds = parse_duration(duration_str)

    if duration_seconds is None:
        await update.message.reply_text(
            "❌ Formato de duración inválido.\n"
            "Usa: 30s, 5m, 2h, 7d"
        )
        return

    # Generar clave
    key = generate_access_key()
    expires_time = time.time() + duration_seconds

    access_keys[key] = {
        'expires': expires_time,
        'duration': duration_seconds,
        'used': False,
        'created': time.time()
    }

    # Formatear tiempo de expiración
    expire_date = datetime.fromtimestamp(expires_time)

    success_text = (
        f"🔑 **Clave generada exitosamente**\n\n"
        f"🎫 **Clave:** `{key}`\n"
        f"⏰ **Duración:** {duration_str}\n"
        f"📅 **Expira:** {expire_date.strftime('%d/%m/%Y %H:%M')}\n\n"
        f"📋 **Para usar la clave:**\n"
        f"`/claim {key}`\n\n"
        f"💡 Comparte esta clave con la persona autorizada."
    )

    await update.message.reply_text(success_text, parse_mode='Markdown')

async def claim_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /claim para reclamar acceso con clave"""
    user_id = update.message.from_user.id

    if is_authorized(user_id):
        await update.message.reply_text("✅ Ya tienes acceso autorizado al bot.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 **Uso:** `/claim [clave]`\n\n"
            "💡 **Ejemplo:** `/claim ABC123DE`\n\n"
            "🔑 Solicita una clave de acceso al propietario del bot."
        )
        return

    key = context.args[0].upper()

    # Limpiar claves expiradas
    clean_expired_keys()

    if key not in access_keys:
        await update.message.reply_text(
            "❌ Clave inválida o expirada.\n"
            "Verifica la clave o solicita una nueva."
        )
        return

    key_data = access_keys[key]

    if key_data['used']:
        await update.message.reply_text(
            "❌ Esta clave ya ha sido utilizada.\n"
            "Solicita una nueva clave al propietario."
        )
        return

    # Autorizar usuario
    authorized_users.add(user_id)
    key_data['used'] = True
    key_data['used_by'] = user_id
    key_data['used_time'] = time.time()

    # Obtener información del usuario
    user = update.message.from_user
    username = f"@{user.username}" if user.username else "Sin username"
    full_name = f"{user.first_name} {user.last_name or ''}".strip()

    # Notificar al propietario
    if OWNER_ID != 0:
        notification_text = (
            f"🔔 **Nueva autorización**\n\n"
            f"👤 **Usuario:** {full_name}\n"
            f"📱 **Username:** {username}\n"
            f"🆔 **ID:** `{user_id}`\n"
            f"🔑 **Clave usada:** `{key}`\n"
            f"⏰ **Tiempo:** {datetime.now().strftime('%d/%m/%Y %H:%M')}"
        )

        try:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=notification_text,
                parse_mode='Markdown'
            )
        except Exception as e:
            print(f"Error enviando notificación al propietario: {e}")

    # Confirmar al usuario
    success_text = (
        f"✅ **¡Acceso autorizado!**\n\n"
        f"🎉 Ya puedes usar el bot completamente.\n"
        f"📥 Envía cualquier enlace de video para descargar.\n\n"
        f"💡 Usa `/help` para ver todas las funciones disponibles."
    )

    await update.message.reply_text(success_text, parse_mode='Markdown')

async def delkey_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /delkey para eliminar claves (solo propietario)"""
    user_id = update.message.from_user.id

    if not is_owner(user_id):
        await update.message.reply_text("❌ Solo el propietario puede eliminar claves.")
        return

    if not context.args:
        await update.message.reply_text(
            "📝 **Uso:** `/delkey [clave]`\n\n"
            "💡 **Ejemplo:** `/delkey ABC123DE`\n\n"
            "🗑️ Esto eliminará la clave permanentemente."
        )
        return

    key = context.args[0].upper()

    if key not in access_keys:
        await update.message.reply_text("❌ Clave no encontrada.")
        return

    # Eliminar clave
    del access_keys[key]

    await update.message.reply_text(
        f"🗑️ **Clave eliminada**\n\n"
        f"🔑 Clave `{key}` ha sido eliminada permanentemente."
    )

async def keys_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /keys para ver claves activas (solo propietario)"""
    user_id = update.message.from_user.id

    if not is_owner(user_id):
        await update.message.reply_text("❌ Solo el propietario puede ver las claves.")
        return

    # Limpiar claves expiradas
    expired_count = clean_expired_keys()

    if not access_keys:
        message = "📝 **Claves activas: 0**\n\n"
        if expired_count > 0:
            message += f"🗑️ Se eliminaron {expired_count} claves expiradas.\n\n"
        message += "💡 Usa `/genkey [duración]` para crear nuevas claves."

        await update.message.reply_text(message)
        return

    keys_text = f"📝 **Claves activas: {len(access_keys)}**\n\n"

    if expired_count > 0:
        keys_text += f"🗑️ Se eliminaron {expired_count} claves expiradas.\n\n"

    for key, data in list(access_keys.items())[:10]:  # Máximo 10 claves
        expire_date = datetime.fromtimestamp(data['expires'])
        status = "✅ Usada" if data['used'] else "⏳ Pendiente"

        keys_text += (
            f"🔑 `{key}`\n"
            f"   📅 Expira: {expire_date.strftime('%d/%m %H:%M')}\n"
            f"   📊 Estado: {status}\n\n"
        )

    if len(access_keys) > 10:
        keys_text += f"... y {len(access_keys) - 10} claves más.\n\n"

    keys_text += "💡 Usa `/delkey [clave]` para eliminar claves específicas."

    await update.message.reply_text(keys_text, parse_mode='Markdown')

async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /users para ver usuarios autorizados (solo propietario)"""
    user_id = update.message.from_user.id

    if not is_owner(user_id):
        await update.message.reply_text("❌ Solo el propietario puede ver los usuarios.")
        return

    total_users = len(authorized_users) + 1  # +1 por el propietario

    users_text = (
        f"👥 **Usuarios autorizados: {total_users}**\n\n"
        f"👑 **Propietario:** `{OWNER_ID}`\n\n"
    )

    if authorized_users:
        users_text += "✅ **Usuarios autorizados:**\n"
        for auth_user_id in list(authorized_users)[:20]:  # Máximo 20 usuarios
            users_text += f"   • `{auth_user_id}`\n"

        if len(authorized_users) > 20:
            users_text += f"   ... y {len(authorized_users) - 20} usuarios más.\n"
    else:
        users_text += "📝 No hay usuarios autorizados adicionales."

    await update.message.reply_text(users_text, parse_mode='Markdown')

@require_auth
async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Maneja URLs enviadas por el usuario"""
    url = update.message.text.strip()

    if not is_valid_url(url):
        await update.message.reply_text(
            "🤖 Envía una URL válida de video para descargar.\n"
            "Ejemplo: https://youtu.be/dQw4w9WgXcQ\n\n"
            "Usa `/help` para ver todas las plataformas soportadas."
        )
        return

    # Obtener información del video
    processing_msg = await update.message.reply_text("🔍 Analizando video...")

    video_info = get_video_info(url)

    await context.bot.delete_message(
        chat_id=update.effective_chat.id, 
        message_id=processing_msg.message_id
    )

    if not video_info:
        # Detectar plataforma para mensaje específico
        platform_msg = ""
        if "youtube.com" in url or "youtu.be" in url:
            platform_msg = (
                "📺 **YouTube detectado**\n"
                "• Intenta con videos más recientes\n"
                "• Algunos videos tienen restricciones regionales\n"
                "• Los livestreams pueden no funcionar\n\n"
            )
        elif "instagram.com" in url:
            platform_msg = (
                "📸 **Instagram detectado**\n"
                "• Los videos privados no funcionan\n"
                "• Intenta con cuentas públicas\n"
                "• Stories tienen tiempo limitado\n\n"
            )
        elif "tiktok.com" in url:
            platform_msg = (
                "🎵 **TikTok detectado**\n"
                "• La mayoría de videos funcionan bien\n"
                "• Intenta copiar el enlace directo\n\n"
            )

        await update.message.reply_text(
            f"❌ No pude procesar este video.\n\n"
            f"{platform_msg}"
            f"**Posibles causas generales:**\n"
            f"• Video privado o restringido\n"
            f"• Problemas temporales de la plataforma\n"
            f"• URL incorrecta o expirada\n\n"
            f"💡 Intenta con otro enlace o plataforma."
        )
        return

    # Mostrar información y opciones de descarga
    info_text = (
        f"📹 *Video encontrado*\n\n"
        f"🏷️ **{video_info['title']}**\n"
        f"👤 {video_info['uploader']}\n"
        f"⏱️ {video_info['duration']} • {video_info['views']}\n\n"
        f"Selecciona la calidad de descarga:"
    )

    # Botones para calidad
    keyboard = [
        [InlineKeyboardButton("🔥 Mejor calidad", callback_data=f"download_best_{url}")],
        [InlineKeyboardButton("📱 Calidad media", callback_data=f"download_medium_{url}")],
        [InlineKeyboardButton("💾 Calidad baja", callback_data=f"download_low_{url}")],
        [InlineKeyboardButton("❌ Cancelar", callback_data="cancel")]
    ]

    reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(
        info_text, 
        parse_mode='Markdown', 
        reply_markup=reply_markup
    )

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Maneja los botones de descarga"""
    query = update.callback_query
    await query.answer()

    if query.data == "cancel":
        await query.edit_message_text("❌ Descarga cancelada.")
        return

    if query.data.startswith("download_"):
        parts = query.data.split("_", 2)
        quality_map = {
            "best": "best[filesize<50M]",
            "medium": "best[height<=720][filesize<50M]",
            "low": "best[height<=480][filesize<50M]"
        }

        quality = parts[1]
        url = parts[2]

        await query.edit_message_text("⬇️ Descargando video... Esto puede tomar unos minutos.")

        # Descargar video
        file_path = await download_video(url, quality_map.get(quality, "best[filesize<50M]"))

        if file_path and os.path.exists(file_path):
            try:
                # Enviar video
                with open(file_path, 'rb') as video_file:
                    await context.bot.send_video(
                        chat_id=query.message.chat_id,
                        video=video_file,
                        caption="✅ Video descargado exitosamente",
                        supports_streaming=True
                    )

                # Limpiar archivo temporal
                os.remove(file_path)
                os.rmdir(os.path.dirname(file_path))

                await query.edit_message_text("✅ ¡Video enviado correctamente!")

            except Exception as e:
                print(f"Error enviando video: {e}")
                await query.edit_message_text(
                    "❌ Error enviando el video.\n"
                    "El archivo puede ser muy grande (>50MB)"
                )
        else:
            await query.edit_message_text(
                "❌ Error descargando el video.\n"
                "Intenta con una calidad más baja."
            )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Maneja mensajes que no son URLs"""
    message = update.message.text

    # Verificar si contiene una URL
    url_pattern = r'https?://[^\s]+'
    urls = re.findall(url_pattern, message)

    if urls:
        # Tomar la primera URL encontrada
        url = urls[0]
        # Crear un nuevo update con solo la URL
        update.message.text = url
        await handle_url(update, context)
    else:
        await update.message.reply_text(
            "🤖 Envía un enlace de video para descargar.\n\n"
            "Ejemplo: https://youtu.be/dQw4w9WgXcQ\n\n"
            "Usa `/help` para ver más información."
        )

def main():
    """Función principal del bot"""
    if not TELEGRAM_BOT_TOKEN:
        print("❌ Error: No se encontró el token del bot de Telegram")
        print("Configura la variable de entorno TELEGRAM_BOT_TOKEN")
        return

    # Inicializar el bot
    application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    # Agregar manejadores
    application.add_handler(CommandHandler('start', start))
    application.add_handler(CommandHandler('help', help_command))
    application.add_handler(CommandHandler('info', info_command))

    # Comandos de administración
    application.add_handler(CommandHandler('genkey', genkey_command))
    application.add_handler(CommandHandler('claim', claim_command))
    application.add_handler(CommandHandler('delkey', delkey_command))
    application.add_handler(CommandHandler('keys', keys_command))
    application.add_handler(CommandHandler('users', users_command))

    application.add_handler(CallbackQueryHandler(button_callback))
    application.add_handler(MessageHandler(filters.Regex(r'https?://'), handle_url))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("🎬 Bot de Descarga de Videos iniciado...")
    print("✅ Servidor web activo en puerto 5000")
    print("📦 yt-dlp configurado para múltiples plataformas")

    # Ejecutar el bot
    application.run_polling()

if __name__ == "__main__":
    # Iniciar servidor web para mantener activo
    keep_alive()
    
    # Iniciar sistema keep-alive para Render (evita que se duerma)
    start_keep_alive()

    # Iniciar bot
    main()