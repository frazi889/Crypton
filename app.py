import logging
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Optional

import requests
from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# =========================
# ENV
# =========================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "10000"))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN missing")

# =========================
# LOGGING
# =========================
logging.basicConfig(
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# =========================
# APIS
# =========================
CBM_LATEST_URL = "https://forex.cbm.gov.mm/api/latest"
CBM_CURRENCIES_URL = "https://forex.cbm.gov.mm/api/currencies"

COINGECKO_SIMPLE_PRICE_URL = "https://api.coingecko.com/api/v3/simple/price"

GOLD_API_URL = "https://api.gold-api.com/price/XAU"

# =========================
# STATES
# =========================
MENU, CONVERT_MODE = range(2)

# =========================
# HEALTH SERVER FOR RENDER
# =========================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Rate Gold Crypto Bot is running")

    def log_message(self, format, *args):
        return


def run_health_server() -> None:
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    logger.info("Health server running on port %s", PORT)
    server.serve_forever()


# =========================
# KEYBOARDS
# =========================
def main_keyboard() -> ReplyKeyboardMarkup:
    keyboard = [
        ["💵 USD/MMK", "฿ THB/MMK"],
        ["💳 SGD/MMK", "🥇 Gold"],
        ["₿ BTC", "Ξ ETH"],
        ["🔄 Convert", "ℹ️ Help"],
        ["❌ Cancel"],
    ]
    return ReplyKeyboardMarkup(
        keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
        input_field_placeholder="Choose an option...",
    )


def back_keyboard() -> ReplyKeyboardMarkup:
    keyboard = [["⬅️ Back"], ["❌ Cancel"]]
    return ReplyKeyboardMarkup(
        keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
        input_field_placeholder="Example: 100 usd to mmk",
    )


# =========================
# HELPERS
# =========================
def format_number(value: float, decimals: int = 2) -> str:
    return f"{value:,.{decimals}f}"


def normalize_rate_value(rate_text: str) -> float:
    return float(rate_text.replace(",", "").strip())


def fetch_cbm_latest() -> dict:
    response = requests.get(CBM_LATEST_URL, timeout=20)
    response.raise_for_status()
    return response.json()


def fetch_cbm_currencies() -> dict:
    response = requests.get(CBM_CURRENCIES_URL, timeout=20)
    response.raise_for_status()
    return response.json()


def get_cbm_rates() -> tuple[dict, str]:
    data = fetch_cbm_latest()
    rates = data.get("rates", {})
    timestamp = data.get("timestamp", "")
    normalized = {code.upper(): normalize_rate_value(value) for code, value in rates.items()}
    normalized["MMK"] = 1.0
    return normalized, str(timestamp)


def get_currency_name_map() -> dict:
    try:
        data = fetch_cbm_currencies()
        return data.get("currencies", {})
    except Exception:
        return {}


def convert_amount(amount: float, src: str, dst: str, rates: dict) -> float:
    src = src.upper()
    dst = dst.upper()

    if src not in rates:
        raise ValueError(f"Unsupported source currency: {src}")
    if dst not in rates:
        raise ValueError(f"Unsupported target currency: {dst}")

    # Convert source to MMK first
    if src == "MMK":
        mmk_value = amount
    else:
        mmk_value = amount * rates[src]

    # Convert MMK to destination
    if dst == "MMK":
        return mmk_value
    return mmk_value / rates[dst]


def fetch_crypto_price(coin_id: str, vs: str = "usd") -> Optional[float]:
    params = {
        "ids": coin_id,
        "vs_currencies": vs,
    }
    response = requests.get(COINGECKO_SIMPLE_PRICE_URL, params=params, timeout=20)
    response.raise_for_status()
    data = response.json()
    if coin_id not in data or vs not in data[coin_id]:
        return None
    return float(data[coin_id][vs])


def fetch_gold_usd_per_ounce() -> Optional[float]:
    response = requests.get(GOLD_API_URL, timeout=20)
    response.raise_for_status()
    data = response.json()

    # gold-api returns "price" in USD for XAU
    price = data.get("price")
    if price is None:
        return None
    return float(price)


def parse_convert_text(text: str):
    pattern = re.compile(
        r"^\s*(\d+(?:\.\d+)?)\s+([a-zA-Z]{3})\s+to\s+([a-zA-Z]{3})\s*$",
        re.IGNORECASE,
    )
    match = pattern.match(text)
    if not match:
        return None
    amount = float(match.group(1))
    src = match.group(2).upper()
    dst = match.group(3).upper()
    return amount, src, dst


def help_text() -> str:
    return (
        "ℹ️ Rate + Gold + Crypto Bot\n\n"
        "အသုံးပြုလို့ရတဲ့ commands:\n"
        "/rate usd\n"
        "/rate thb\n"
        "/rate sgd\n"
        "/gold\n"
        "/crypto btc\n"
        "/crypto eth\n"
        "/convert 100 usd to mmk\n\n"
        "Button menu နဲ့လည်း သုံးလို့ရပါတယ်။"
    )


# =========================
# COMMON NAVIGATION
# =========================
def is_back(text: str) -> bool:
    return text.strip() == "⬅️ Back"


def is_cancel(text: str) -> bool:
    return text.strip() == "❌ Cancel"


async def go_main_menu(update: Update, message_text: str = "🏠 Main Menu ကိုပြန်ရောက်ပါပြီ။") -> int:
    await update.effective_message.reply_text(
        message_text,
        reply_markup=main_keyboard(),
    )
    return MENU


# =========================
# COMMANDS
# =========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (
        "👋 Welcome to Rate + Gold + Crypto Bot!\n\n"
        "ဒီ bot က:\n"
        "✅ USD / THB / SGD → MMK rates ပြမယ်\n"
        "✅ Gold price ပြမယ်\n"
        "✅ BTC / ETH prices ပြမယ်\n"
        "✅ Currency conversion လုပ်ပေးမယ်\n\n"
        "အောက်က buttons တွေကိုနှိပ်ပြီး သုံးနိုင်ပါတယ်။"
    )
    await update.effective_message.reply_text(
        text,
        reply_markup=main_keyboard(),
    )
    return MENU


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.effective_message.reply_text(
        help_text(),
        reply_markup=main_keyboard(),
    )
    return MENU


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.effective_message.reply_text(
        "❌ Process cancelled.\n\n/start နဲ့ပြန်စနိုင်ပါတယ်။",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


async def rate_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.effective_message.reply_text("အသုံးပြုနည်း: /rate usd")
        return

    code = context.args[0].upper()

    try:
        rates, timestamp = get_cbm_rates()
        names = get_currency_name_map()

        if code not in rates:
            await update.effective_message.reply_text(f"❌ {code} ကိုမသိပါ။")
            return

        if code == "MMK":
            await update.effective_message.reply_text("1 MMK = 1 MMK")
            return

        name = names.get(code, code)
        mmk_value = rates[code]

        await update.effective_message.reply_text(
            f"💱 {code}/MMK Rate\n\n"
            f"Currency: {name}\n"
            f"1 {code} = {format_number(mmk_value)} MMK\n"
            f"Timestamp: {timestamp}"
        )
    except Exception as exc:
        logger.warning("Rate lookup failed: %s", exc)
        await update.effective_message.reply_text("❌ Rate မရသေးပါ။ နောက်တစ်ခါပြန်စမ်းပါ။")


async def gold_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        gold_usd = fetch_gold_usd_per_ounce()
        rates, timestamp = get_cbm_rates()
        usd_to_mmk = rates["USD"]

        if gold_usd is None:
            await update.effective_message.reply_text("❌ Gold price မရသေးပါ။")
            return

        gold_mmk = gold_usd * usd_to_mmk

        await update.effective_message.reply_text(
            "🥇 Gold Price\n\n"
            f"1 XAU ≈ {format_number(gold_usd)} USD\n"
            f"1 XAU ≈ {format_number(gold_mmk)} MMK\n"
            f"USD/MMK: {format_number(usd_to_mmk)}\n"
            f"Timestamp: {timestamp}"
        )
    except Exception as exc:
        logger.warning("Gold lookup failed: %s", exc)
        await update.effective_message.reply_text("❌ Gold price မရသေးပါ။ နောက်တစ်ခါပြန်စမ်းပါ။")


async def crypto_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.effective_message.reply_text("အသုံးပြုနည်း: /crypto btc  သို့ /crypto eth")
        return

    symbol = context.args[0].lower().strip()
    mapping = {
        "btc": "bitcoin",
        "eth": "ethereum",
    }

    coin_id = mapping.get(symbol)
    if not coin_id:
        await update.effective_message.reply_text("❌ BTC နဲ့ ETH ပဲ support လုပ်ထားပါတယ်။")
        return

    try:
        usd_price = fetch_crypto_price(coin_id, "usd")
        if usd_price is None:
            await update.effective_message.reply_text("❌ Crypto price မရသေးပါ။")
            return

        rates, timestamp = get_cbm_rates()
        mmk_price = usd_price * rates["USD"]

        await update.effective_message.reply_text(
            f"🪙 {symbol.upper()} Price\n\n"
            f"USD: {format_number(usd_price)}\n"
            f"MMK: {format_number(mmk_price)}\n"
            f"Timestamp: {timestamp}"
        )
    except Exception as exc:
        logger.warning("Crypto lookup failed: %s", exc)
        await update.effective_message.reply_text("❌ Crypto price မရသေးပါ။ နောက်တစ်ခါပြန်စမ်းပါ။")


async def convert_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if len(context.args) < 4:
        await update.effective_message.reply_text("အသုံးပြုနည်း: /convert 100 usd to mmk")
        return

    text = " ".join(context.args)
    parsed = parse_convert_text(text)
    if not parsed:
        await update.effective_message.reply_text("ဥပမာ: /convert 100 usd to mmk")
        return

    amount, src, dst = parsed

    try:
        rates, timestamp = get_cbm_rates()
        result = convert_amount(amount, src, dst, rates)

        await update.effective_message.reply_text(
            "🔄 Convert Result\n\n"
            f"{format_number(amount)} {src} = {format_number(result)} {dst}\n"
            f"Timestamp: {timestamp}"
        )
    except Exception as exc:
        logger.warning("Convert failed: %s", exc)
        await update.effective_message.reply_text("❌ Convert မလုပ်နိုင်သေးပါ။ currency code ကိုစစ်ပါ။")


# =========================
# MENU HANDLER
# =========================
async def menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.effective_message.text or "").strip()

    if text == "💵 USD/MMK":
        context.args = ["usd"]
        await rate_command(update, context)
        return MENU

    if text == "฿ THB/MMK":
        context.args = ["thb"]
        await rate_command(update, context)
        return MENU

    if text == "💳 SGD/MMK":
        context.args = ["sgd"]
        await rate_command(update, context)
        return MENU

    if text == "🥇 Gold":
        await gold_command(update, context)
        return MENU

    if text == "₿ BTC":
        context.args = ["btc"]
        await crypto_command(update, context)
        return MENU

    if text == "Ξ ETH":
        context.args = ["eth"]
        await crypto_command(update, context)
        return MENU

    if text == "🔄 Convert":
        await update.effective_message.reply_text(
            "🔄 ဒီ format နဲ့ပို့ပါ:\n\n100 usd to mmk\n5000 mmk to usd\n200 sgd to thb",
            reply_markup=back_keyboard(),
        )
        return CONVERT_MODE

    if text == "ℹ️ Help":
        await update.effective_message.reply_text(
            help_text(),
            reply_markup=main_keyboard(),
        )
        return MENU

    if is_cancel(text):
        return await cancel(update, context)

    await update.effective_message.reply_text(
        "အောက်က buttons တွေထဲက တစ်ခုရွေးပါ။",
        reply_markup=main_keyboard(),
    )
    return MENU


# =========================
# CONVERT MODE
# =========================
async def convert_mode_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.effective_message.text or "").strip()

    if is_back(text):
        return await go_main_menu(update)

    if is_cancel(text):
        return await cancel(update, context)

    parsed = parse_convert_text(text)
    if not parsed:
        await update.effective_message.reply_text(
            "❌ Format မှားနေပါတယ်。\n\nဥပမာ:\n100 usd to mmk\n200 sgd to thb",
            reply_markup=back_keyboard(),
        )
        return CONVERT_MODE

    amount, src, dst = parsed

    try:
        rates, timestamp = get_cbm_rates()
        result = convert_amount(amount, src, dst, rates)

        await update.effective_message.reply_text(
            "🔄 Convert Result\n\n"
            f"{format_number(amount)} {src} = {format_number(result)} {dst}\n"
            f"Timestamp: {timestamp}",
            reply_markup=back_keyboard(),
        )
    except Exception as exc:
        logger.warning("Convert mode failed: %s", exc)
        await update.effective_message.reply_text(
            "❌ Convert မလုပ်နိုင်သေးပါ။ currency code ကိုစစ်ပါ။",
            reply_markup=back_keyboard(),
        )

    return CONVERT_MODE


# =========================
# MAIN
# =========================
def main() -> None:
    threading.Thread(target=run_health_server, daemon=True).start()

    app = Application.builder().token(BOT_TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            MENU: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, menu_handler),
            ],
            CONVERT_MODE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, convert_mode_handler),
            ],
        },
        fallbacks=[
            CommandHandler("help", help_command),
            CommandHandler("cancel", cancel),
        ],
        allow_reentry=True,
    )

    app.add_handler(conv_handler)
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("rate", rate_command))
    app.add_handler(CommandHandler("gold", gold_command))
    app.add_handler(CommandHandler("crypto", crypto_command))
    app.add_handler(CommandHandler("convert", convert_command))
    app.add_handler(CommandHandler("cancel", cancel))

    logger.info("Starting Rate + Gold + Crypto Bot with polling...")
    app.run_polling(
        allowed_updates=["message"],
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
