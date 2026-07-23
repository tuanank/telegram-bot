
import os
import re
import json
import time
import sqlite3
import threading
import urllib.parse
import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Dict, Any

import requests
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

APP_TITLE = "duc dung shop 24/7"
DB_FILE = "tele_shop.sqlite3"
CONFIG_FILE = "tele_shop_config.json"
DEFAULT_VIETQR_TEMPLATE = "compact2"

VIETQR_BANKS = [
    ("Vietcombank", "vietcombank"),
    ("Techcombank", "techcombank"),
    ("MB Bank", "mbbank"),
    ("ACB", "acb"),
    ("VietinBank", "vietinbank"),
    ("BIDV", "bidv"),
    ("Sacombank", "sacombank"),
    ("TPBank", "tpbank"),
]

SIEUTHICODE_V3_ENDPOINTS = {
    "TPBank": "historyapitpbv3",
    "Vietcombank": "historyapivcbv3",
    "ACB": "historyapiacbv3",
    "MBBank": "historyapimbv3",
    "BIDV": "historyapibidvv3",
    "VietinBank": "historyapiviettinv3",
    "SeaBank": "historyapiseabankv3",
    "MSB": "historyapimsbv3",
    "Timo": "historyapitimov3",
}

ADMIN_MODE = set()

@dataclass
class BotConfig:
    admin_id: int = 7305897951
    bot_token: str = "8683941643:AAGh9lfTUIvKovj01kKlhKN8veJEnvj-8q8"
    start_video_path: str = ""
    vietqr_bank_name: str = "Vietcombank"
    vietqr_bank_id: str = "vietcombank"
    vietqr_stk: str = "1066207939"
    vietqr_ctk: str = "NGUYEN DUC DUNG"
    vietqr_template: str = DEFAULT_VIETQR_TEMPLATE
    bank_v3_name: str = "Vietcombank"
    bank_v3_password: str = ""
    bank_v3_stk: str = ""
    bank_v3_token: str = ""
    poll_interval: int = 15
    auto_bank_api_text: str = ""

def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def safe_int(x, default=0) -> int:
    try:
        return int(str(x).replace(",", "").strip())
    except Exception:
        return default

def parse_pipe(text: str) -> List[str]:
    return [x.strip() for x in text.split("|")]

def vietqr_image_url(bank_id: str, account_no: str, template: str, amount: int, add_info: str, account_name: str) -> str:
    base = f"https://img.vietqr.io/image/{bank_id}-{account_no}-{template}.png"
    qs = {
        "amount": str(max(0, int(amount))),
        "addInfo": add_info,
        "accountName": account_name or "",
    }
    return base + "?" + urllib.parse.urlencode(qs, safe="")

def build_sieuthicode_url(bank_name: str, password: str, stk: str, token: str) -> str:
    ep = SIEUTHICODE_V3_ENDPOINTS.get(bank_name)
    if not ep:
        raise ValueError(f"Ngân hàng V3 không được hỗ trợ: {bank_name}")
    return f"https://api.sieuthicode.net/{ep}/{password}/{stk}/{token}"

def load_config() -> BotConfig:
    if not os.path.exists(CONFIG_FILE):
        return BotConfig()
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return BotConfig(**data)
    except Exception:
        return BotConfig()

def save_config(cfg: BotConfig):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg.__dict__, f, ensure_ascii=False, indent=2)

def db_connect():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = db_connect()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        balance INTEGER DEFAULT 0,
        ref_by INTEGER,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS categories(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        is_active INTEGER DEFAULT 1
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS products(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category_id INTEGER,
        name TEXT NOT NULL,
        price INTEGER NOT NULL,
        stock INTEGER DEFAULT 0,
        deliver_text TEXT DEFAULT '',
        is_active INTEGER DEFAULT 1
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        product_id INTEGER,
        price INTEGER,
        discount INTEGER DEFAULT 0,
        final_price INTEGER,
        coupon_code TEXT,
        status TEXT,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS deposits(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        amount INTEGER,
        description TEXT,
        trans_id TEXT,
        status TEXT,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS coupons(
        code TEXT PRIMARY KEY,
        discount_amount INTEGER DEFAULT 0,
        discount_percent INTEGER DEFAULT 0,
        apply_product_id INTEGER DEFAULT NULL,
        min_order INTEGER DEFAULT 0,
        is_active INTEGER DEFAULT 1,
        max_uses INTEGER DEFAULT 0,
        used_count INTEGER DEFAULT 0
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS affiliate(
        user_id INTEGER PRIMARY KEY,
        percent INTEGER DEFAULT 5
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS affiliate_earnings(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        referrer_id INTEGER,
        referred_user_id INTEGER,
        order_id INTEGER,
        amount INTEGER,
        created_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS bank_seen(
        transaction_id TEXT PRIMARY KEY,
        seen_at TEXT
    )
    """)

    conn.commit()
    conn.close()

def upsert_user(tg_user):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM users WHERE user_id=?", (tg_user.id,))
    row = cur.fetchone()
    if row is None:
        cur.execute(
            "INSERT INTO users(user_id, username, first_name, balance, ref_by, created_at) VALUES(?,?,?,?,?,?)",
            (tg_user.id, tg_user.username or "", tg_user.first_name or "", 0, None, now_str())
        )
    else:
        cur.execute(
            "UPDATE users SET username=?, first_name=? WHERE user_id=?",
            (tg_user.username or "", tg_user.first_name or "", tg_user.id)
        )
    conn.commit()
    conn.close()

def set_ref_if_empty(user_id: int, ref_by: int):
    if user_id == ref_by:
        return
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT ref_by FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    if row and row["ref_by"] is None:
        cur.execute("UPDATE users SET ref_by=? WHERE user_id=?", (ref_by, user_id))
    conn.commit()
    conn.close()

def get_user(user_id: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return row

def get_balance(user_id: int) -> int:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT balance FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return int(row["balance"] or 0) if row else 0

def add_balance(user_id: int, amount: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("""
        INSERT OR IGNORE INTO users(user_id, username, first_name, balance, ref_by, created_at)
        VALUES(?, '', '', 0, NULL, ?)
    """, (int(user_id), now_str()))
    cur.execute("""
        UPDATE users 
        SET balance = COALESCE(balance,0) + ? 
        WHERE user_id=?
    """, (int(amount), int(user_id)))
    conn.commit()
    conn.close()

def subtract_balance(user_id: int, amount: int) -> bool:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT balance FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        return False
    bal = int(row["balance"] or 0)
    if bal < amount:
        conn.close()
        return False
    cur.execute("UPDATE users SET balance = balance - ? WHERE user_id=?", (int(amount), user_id))
    conn.commit()
    conn.close()
    return True

def add_category(name: str) -> int:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("INSERT INTO categories(name, is_active) VALUES(?,1)", (name,))
    conn.commit()
    cid = cur.lastrowid
    conn.close()
    return cid

def edit_category(cid: int, name: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("UPDATE categories SET name=? WHERE id=?", (name, cid))
    conn.commit()
    conn.close()

def delete_category(cid: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("UPDATE categories SET is_active=0 WHERE id=?", (cid,))
    conn.commit()
    conn.close()

def list_categories():
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM categories WHERE is_active=1 ORDER BY id DESC")
    rows = cur.fetchall()
    conn.close()
    return rows

def add_product(category_id: int, name: str, price: int, stock: int, deliver_text: str) -> int:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO products(category_id, name, price, stock, deliver_text, is_active) VALUES(?,?,?,?,?,1)",
        (category_id, name, int(price), int(stock), deliver_text or "")
    )
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return pid

def edit_product(pid: int, name: str, price: int, stock: int, deliver_text: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute(
        "UPDATE products SET name=?, price=?, stock=?, deliver_text=? WHERE id=?",
        (name, int(price), int(stock), deliver_text or "", pid)
    )
    conn.commit()
    conn.close()

def delete_product(pid: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("UPDATE products SET is_active=0 WHERE id=?", (pid,))
    conn.commit()
    conn.close()

def list_products_by_category(cid: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, name, price, stock FROM products
        WHERE is_active=1 AND category_id=?
        ORDER BY id DESC
    """, (cid,))
    rows = cur.fetchall()
    conn.close()
    return rows

def get_product(pid: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT * FROM products WHERE id=? AND is_active=1", (pid,))
    row = cur.fetchone()
    conn.close()
    return row

def decrement_stock(pid: int) -> bool:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT stock FROM products WHERE id=?", (pid,))
    row = cur.fetchone()
    if not row:
        conn.close()
        return False
    stock = int(row["stock"] or 0)
    if stock <= 0:
        conn.close()
        return False
    cur.execute("UPDATE products SET stock = stock - 1 WHERE id=?", (pid,))
    conn.commit()
    conn.close()
    return True

def upsert_coupon(code: str, discount_amount: int, discount_percent: int, apply_product_id: Optional[int], min_order: int, max_uses: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO coupons(code, discount_amount, discount_percent, apply_product_id, min_order, is_active, max_uses, used_count)
        VALUES(?,?,?,?,?,1,?,0)
        ON CONFLICT(code) DO UPDATE SET
            discount_amount=excluded.discount_amount,
            discount_percent=excluded.discount_percent,
            apply_product_id=excluded.apply_product_id,
            min_order=excluded.min_order,
            max_uses=excluded.max_uses,
            is_active=1
    """, (code.upper(), int(discount_amount), int(discount_percent), apply_product_id, int(min_order), int(max_uses)))
    conn.commit()
    conn.close()

def disable_coupon(code: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("UPDATE coupons SET is_active=0 WHERE code=?", (code.upper(),))
    conn.commit()
    conn.close()

def get_coupon(code: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT * FROM coupons WHERE code=? AND is_active=1", (code.upper(),))
    row = cur.fetchone()
    conn.close()
    return row

def mark_coupon_used(code: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("UPDATE coupons SET used_count = used_count + 1 WHERE code=?", (code.upper(),))
    conn.commit()
    conn.close()

def get_aff_percent(user_id: int) -> int:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT percent FROM affiliate WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT OR IGNORE INTO affiliate(user_id, percent) VALUES(?,5)", (user_id,))
        conn.commit()
        conn.close()
        return 5
    conn.close()
    return int(row["percent"] or 5)

def set_aff_percent(user_id: int, percent: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("INSERT INTO affiliate(user_id, percent) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET percent=excluded.percent", (user_id, int(percent)))
    conn.commit()
    conn.close()

def add_aff_earning(referrer_id: int, referred_user_id: int, order_id: int, amount: int):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO affiliate_earnings(referrer_id, referred_user_id, order_id, amount, created_at) VALUES(?,?,?,?,?)",
        (referrer_id, referred_user_id, order_id, int(amount), now_str())
    )
    conn.commit()
    conn.close()

def create_order(user_id: int, product_id: int, price: int, discount: int, final_price: int, coupon_code: Optional[str], status: str) -> int:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO orders(user_id, product_id, price, discount, final_price, coupon_code, status, created_at)
        VALUES(?,?,?,?,?,?,?,?)
    """, (user_id, product_id, int(price), int(discount), int(final_price), coupon_code, status, now_str()))
    conn.commit()
    oid = cur.lastrowid
    conn.close()
    return oid

def list_orders(user_id: int, limit: int = 20):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("""
        SELECT o.id, o.final_price, o.status, o.created_at, p.name AS product_name
        FROM orders o
        LEFT JOIN products p ON p.id=o.product_id
        WHERE o.user_id=?
        ORDER BY o.id DESC
        LIMIT ?
    """, (user_id, int(limit)))
    rows = cur.fetchall()
    conn.close()
    return rows

def create_deposit(user_id: int, amount: int, description: str, trans_id: str, status: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO deposits(user_id, amount, description, trans_id, status, created_at)
        VALUES(?,?,?,?,?,?)
    """, (user_id, int(amount), description or "", trans_id or "", status, now_str()))
    conn.commit()
    conn.close()

def bank_tx_seen(transaction_id: str) -> bool:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("SELECT transaction_id FROM bank_seen WHERE transaction_id=?", (transaction_id,))
    row = cur.fetchone()
    conn.close()
    return row is not None

def mark_bank_tx_seen(transaction_id: str):
    conn = db_connect()
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO bank_seen(transaction_id, seen_at) VALUES(?,?)", (transaction_id, now_str()))
    conn.commit()
    conn.close()

def extract_napid(description: str) -> int:
    match = re.search(r"napid\s*(\d+)", description, re.IGNORECASE)
    if match:
        return safe_int(match.group(1), 0)
    return 0

def user_main_keyboard(user_id: int) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("📦 Chuyên mục", callback_data="u:cats")],
        [InlineKeyboardButton("💳 Nạp tiền", callback_data="u:deposit"),
         InlineKeyboardButton("🧾 Lịch sử", callback_data="u:history")],
        [InlineKeyboardButton("🤝 Tiếp thị liên kết", callback_data="u:aff")],
    ]
    if user_id in ADMIN_MODE:
        buttons.append([InlineKeyboardButton("🛠 Bảng điều khiển", callback_data="a:panel")])
    return InlineKeyboardMarkup(buttons)

def admin_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("➕ Thêm chuyên mục", callback_data="a:addcat"),
         InlineKeyboardButton("✏️ Sửa chuyên mục", callback_data="a:editcat")],
        [InlineKeyboardButton("🗑 Xóa chuyên mục", callback_data="a:delcat")],
        [InlineKeyboardButton("➕ Thêm sản phẩm", callback_data="a:addprod"),
         InlineKeyboardButton("✏️ Sửa sản phẩm", callback_data="a:editprod")],
        [InlineKeyboardButton("🗑 Xóa sản phẩm", callback_data="a:delprod")],
        [InlineKeyboardButton("🏷 Coupon", callback_data="a:addcoupon"),
         InlineKeyboardButton("🚫 Tắt Coupon", callback_data="a:delcoupon")],
        [InlineKeyboardButton("💸 Hoa hồng", callback_data="a:setcomm")],
        [InlineKeyboardButton("📣 Phát sóng", callback_data="a:broadcast")],
        [InlineKeyboardButton("⬅️ Quay lại", callback_data="u:home")],
    ]
    return InlineKeyboardMarkup(buttons)

def coupon_choice_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("✅ Có", callback_data="u:coupon_yes"),
         InlineKeyboardButton("❌ Không", callback_data="u:coupon_no")],
        [InlineKeyboardButton("⬅️ Hủy", callback_data="u:home")]
    ]
    return InlineKeyboardMarkup(buttons)

class BotRunner:
    def __init__(self):
        self.cfg = load_config()
        self._app = None
        self._bot_thread = None
        self._bank_thread = None
        self._stop_event = threading.Event()
        self._bot_loop = None
        self._bot_username = None
        self._buy_cache = {}

    def log(self, msg: str):
        print(f"[{now_str()}] {msg}")

    def is_admin(self, user_id: int) -> bool:
        return user_id == int(self.cfg.admin_id or 0)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        upsert_user(user)

        if context.args:
            arg = context.args[0].strip()
            if arg.lower().startswith("ref_"):
                ref_id = safe_int(arg.split("_", 1)[1], 0)
                if ref_id > 0:
                    set_ref_if_empty(user.id, ref_id)

        if self.cfg.start_video_path and os.path.exists(self.cfg.start_video_path):
            try:
                with open(self.cfg.start_video_path, "rb") as video:
                    await update.message.reply_video(video=video, caption="🎉 Chào mừng bạn!")
            except Exception as e:
                self.log(f"Lỗi gửi video: {e}")

        balance = get_balance(user.id)
        text = (
            f"👋 Xin chào <b>{user.first_name}</b>\n"
            f"💰 Số dư: <b>{balance:,} VND</b>\n\n"
            f"Chọn chức năng bên dưới:"
        )
        await update.message.reply_text(
            text,
            reply_markup=user_main_keyboard(user.id),
            parse_mode=ParseMode.HTML
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        text = (
            "📌 Lệnh:\n"
            "/start - Khởi động bot\n"
            "/checkadmin - Bật chế độ admin\n"
            "/help - Hiển thị trợ giúp\n\n"
            "Lệnh admin sau /checkadmin:\n"
            "Sử dụng các nút trong Bảng điều khiển"
        )
        await update.message.reply_text(text)

    async def cmd_checkadmin(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        upsert_user(user)
        if user.id == int(self.cfg.admin_id or 0):
            ADMIN_MODE.add(user.id)
            await update.message.reply_text(
                "✅ Đã bật chế độ admin",
                reply_markup=user_main_keyboard(user.id)
            )
        else:
            await update.message.reply_text("❌ Bạn không phải là admin")

    async def cmd_addcat(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        name = " ".join(context.args).strip()
        if not name:
            await update.message.reply_text("Cách dùng: /addcat Tên chuyên mục")
            return
        cid = add_category(name)
        await update.message.reply_text(f"✅ Đã thêm chuyên mục #{cid}: {name}")

    async def cmd_editcat(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        if len(context.args) < 2:
            await update.message.reply_text("Cách dùng: /editcat ID Tên mới")
            return
        cid = safe_int(context.args[0], 0)
        name = " ".join(context.args[1:]).strip()
        if cid <= 0 or not name:
            await update.message.reply_text("❌ Dữ liệu không hợp lệ")
            return
        edit_category(cid, name)
        await update.message.reply_text(f"✅ Đã sửa chuyên mục #{cid} -> {name}")

    async def cmd_delcat(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        if len(context.args) < 1:
            await update.message.reply_text("Cách dùng: /delcat ID")
            return
        cid = safe_int(context.args[0], 0)
        if cid <= 0:
            await update.message.reply_text("❌ ID không hợp lệ")
            return
        delete_category(cid)
        await update.message.reply_text(f"✅ Đã xóa chuyên mục #{cid}")

    async def cmd_addprod(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        raw = update.message.text.replace("/addprod", "", 1).strip()
        parts = parse_pipe(raw)
        if len(parts) < 5:
            await update.message.reply_text("Cách dùng: /addprod CAT_ID | Tên SP | Giá | Kho | Nội dung giao")
            return
        cid = safe_int(parts[0], 0)
        name = parts[1]
        price = safe_int(parts[2], 0)
        stock = safe_int(parts[3], 0)
        deliver = parts[4]
        if cid <= 0 or not name or price <= 0:
            await update.message.reply_text("❌ Dữ liệu không hợp lệ")
            return
        pid = add_product(cid, name, price, stock, deliver)
        await update.message.reply_text(f"✅ Đã thêm sản phẩm #{pid}: {name}")

    async def cmd_editprod(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        raw = update.message.text.replace("/editprod", "", 1).strip()
        parts = parse_pipe(raw)
        if len(parts) < 5:
            await update.message.reply_text("Cách dùng: /editprod PROD_ID | Tên SP | Giá | Kho | Nội dung giao")
            return
        pid = safe_int(parts[0], 0)
        name = parts[1]
        price = safe_int(parts[2], 0)
        stock = safe_int(parts[3], 0)
        deliver = parts[4]
        if pid <= 0 or not name or price <= 0:
            await update.message.reply_text("❌ Dữ liệu không hợp lệ")
            return
        edit_product(pid, name, price, stock, deliver)
        await update.message.reply_text(f"✅ Đã sửa sản phẩm #{pid}")

    async def cmd_delprod(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        if len(context.args) < 1:
            await update.message.reply_text("Cách dùng: /delprod PROD_ID")
            return
        pid = safe_int(context.args[0], 0)
        if pid <= 0:
            await update.message.reply_text("❌ ID không hợp lệ")
            return
        delete_product(pid)
        await update.message.reply_text(f"✅ Đã xóa sản phẩm #{pid}")

    async def cmd_coupon(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        raw = update.message.text.replace("/coupon", "", 1).strip()
        parts = parse_pipe(raw)
        if len(parts) < 6:
            await update.message.reply_text("Cách dùng: /coupon CODE | số_tiền_giảm | %_giảm | all/PROD_ID | đơn_tối_thiểu | số_lần_dùng")
            return
        code = parts[0].upper()
        damt = safe_int(parts[1], 0)
        dpct = safe_int(parts[2], 0)
        ap = parts[3].lower()
        min_order = safe_int(parts[4], 0)
        max_uses = safe_int(parts[5], 0)
        apply_pid = None if ap == "all" else safe_int(ap, 0)
        if not code:
            await update.message.reply_text("❌ Mã rỗng")
            return
        if dpct < 0 or dpct > 100:
            await update.message.reply_text("❌ % giảm không hợp lệ (0-100)")
            return
        upsert_coupon(code, damt, dpct, apply_pid, min_order, max_uses)
        await update.message.reply_text(f"✅ Đã tạo/cập nhật coupon {code}")

    async def cmd_couponoff(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        if len(context.args) < 1:
            await update.message.reply_text("Cách dùng: /couponoff CODE")
            return
        code = context.args[0].upper()
        disable_coupon(code)
        await update.message.reply_text(f"✅ Đã tắt coupon {code}")

    async def cmd_setcomm(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        if len(context.args) < 2:
            await update.message.reply_text("Cách dùng: /setcomm USER_ID PHẦN_TRĂM")
            return
        uid = safe_int(context.args[0], 0)
        pct = safe_int(context.args[1], 0)
        if uid <= 0 or pct < 0 or pct > 100:
            await update.message.reply_text("❌ Dữ liệu không hợp lệ")
            return
        set_aff_percent(uid, pct)
        await update.message.reply_text(f"✅ Đã set hoa hồng user {uid}: {pct}%")

    async def cmd_broadcast(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
            await update.message.reply_text("❌ Cần chế độ admin")
            return
        msg = update.message.text.replace("/broadcast", "", 1).strip()
        if not msg:
            await update.message.reply_text("Cách dùng: /broadcast Nội dung")
            return
        conn = db_connect()
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users")
        users = [int(r["user_id"]) for r in cur.fetchall()]
        conn.close()
        sent = 0
        failed = 0
        for uid in users:
            try:
                await context.bot.send_message(chat_id=uid, text=msg)
                sent += 1
            except Exception:
                failed += 1
        await update.message.reply_text(f"✅ Phát sóng hoàn tất. Đã gửi: {sent}, Thất bại: {failed}")

    async def callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        user = query.from_user
        upsert_user(user)

        data = query.data or ""

        if data == "u:home":
            balance = get_balance(user.id)
            await query.edit_message_text(
                f"🏠 Trang chủ\n💰 Số dư: <b>{balance:,} VND</b>",
                reply_markup=user_main_keyboard(user.id),
                parse_mode=ParseMode.HTML
            )
            return

        if data == "u:cats":
            categories = list_categories()
            if not categories:
                await query.edit_message_text(
                    "❌ Chưa có chuyên mục",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            buttons = []
            for cat in categories:
                buttons.append([InlineKeyboardButton(f"📁 {cat['name']}", callback_data=f"u:cat:{cat['id']}")])
            buttons.append([InlineKeyboardButton("⬅️ Quay lại", callback_data="u:home")])
            await query.edit_message_text(
                "📦 Chọn chuyên mục:",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
            return

        if data.startswith("u:cat:"):
            cid = safe_int(data.split(":")[2], 0)
            products = list_products_by_category(cid)
            if not products:
                await query.edit_message_text(
                    "❌ Chưa có sản phẩm",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            buttons = []
            for prod in products:
                buttons.append([InlineKeyboardButton(
                    f"🛒 {prod['name']} — {prod['price']:,} VND (Kho: {prod['stock']})",
                    callback_data=f"u:prod:{prod['id']}"
                )])
            buttons.append([InlineKeyboardButton("⬅️ Quay lại", callback_data="u:cats")])
            await query.edit_message_text(
                "🛍 Chọn sản phẩm:",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
            return

        if data.startswith("u:prod:"):
            pid = safe_int(data.split(":")[2], 0)
            product = get_product(pid)
            if not product:
                await query.edit_message_text(
                    "❌ Không tìm thấy sản phẩm",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            text = (
                f"🛒 <b>{product['name']}</b>\n"
                f"💵 Giá: <b>{int(product['price']):,} VND</b>\n"
                f"📦 Kho: <b>{int(product['stock']):,}</b>\n\n"
                f"Bạn muốn mua?"
            )
            buttons = [
                [InlineKeyboardButton("✅ Mua ngay", callback_data=f"u:buy:{pid}")],
                [InlineKeyboardButton("⬅️ Quay lại", callback_data="u:cats")]
            ]
            await query.edit_message_text(
                text,
                reply_markup=InlineKeyboardMarkup(buttons),
                parse_mode=ParseMode.HTML
            )
            return

        if data.startswith("u:buy:"):
            pid = safe_int(data.split(":")[2], 0)
            product = get_product(pid)
            if not product:
                await query.edit_message_text(
                    "❌ Không tìm thấy sản phẩm",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            if int(product["stock"] or 0) <= 0:
                await query.edit_message_text(
                    "❌ Hết hàng",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            self._buy_cache[user.id] = {"product_id": pid}
            await query.edit_message_text(
                "🏷 Bạn có mã giảm giá không?",
                reply_markup=coupon_choice_keyboard()
            )
            return

        if data == "u:coupon_no":
            await self.finalize_purchase(user.id, None, query.message, context)
            return

        if data == "u:coupon_yes":
            await query.edit_message_text(
                "📩 Hãy gửi <b>mã giảm giá</b>:",
                parse_mode=ParseMode.HTML
            )
            context.user_data["waiting_coupon"] = True
            return

        if data == "u:deposit":
            if not self.cfg.vietqr_stk or not self.cfg.vietqr_ctk:
                await query.edit_message_text(
                    "❌ Admin chưa cấu hình VietQR",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            await query.edit_message_text("💳 Nhập số tiền cần nạp (VD: 50000):")
            context.user_data["waiting_deposit_amount"] = True
            return

        if data == "u:history":
            orders = list_orders(user.id, limit=15)
            if not orders:
                await query.edit_message_text(
                    "🧾 Chưa có đơn hàng",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            lines = ["🧾 <b>Lịch sử mua hàng</b> (15 đơn gần nhất):\n"]
            for order in orders:
                lines.append(
                    f"#{order['id']} • {order['product_name'] or 'Sản phẩm'} • "
                    f"{int(order['final_price']):,} VND • {order['status']} • {order['created_at']}"
                )
            await query.edit_message_text(
                "\n".join(lines),
                reply_markup=user_main_keyboard(user.id),
                parse_mode=ParseMode.HTML
            )
            return

        if data == "u:aff":
            if not self._bot_username:
                try:
                    me = await context.bot.get_me()
                    self._bot_username = me.username
                except Exception:
                    self._bot_username = "YourBot"
            link = f"https://t.me/{self._bot_username}?start=ref_{user.id}"
            percent = get_aff_percent(user.id)
            conn = db_connect()
            cur = conn.cursor()
            cur.execute("SELECT COALESCE(SUM(amount),0) AS total FROM affiliate_earnings WHERE referrer_id=?", (user.id,))
            total = int(cur.fetchone()["total"] or 0)
            conn.close()
            text = (
                "🤝 <b>Tiếp thị liên kết</b>\n"
                f"🔗 Link giới thiệu: <code>{link}</code>\n"
                f"💸 Tỷ lệ hoa hồng: <b>{percent}%</b>\n"
                f"🏦 Tổng hoa hồng: <b>{total:,} VND</b>\n\n"
                "Chia sẻ link của bạn, khi người khác mua bạn sẽ nhận hoa hồng!"
            )
            await query.edit_message_text(
                text,
                reply_markup=user_main_keyboard(user.id),
                parse_mode=ParseMode.HTML
            )
            return

        if data == "a:panel":
            if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
                await query.edit_message_text(
                    "❌ Chưa bật admin. Dùng /checkadmin",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            await query.edit_message_text(
                "🛠 <b>Bảng điều khiển Admin</b>",
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML
            )
            return

        if data.startswith("a:"):
            if not self.is_admin(user.id) or user.id not in ADMIN_MODE:
                await query.edit_message_text(
                    "❌ Bạn không có quyền",
                    reply_markup=user_main_keyboard(user.id)
                )
                return

            action = data.split(":")[1]
            if action == "addcat":
                await query.edit_message_text(
                    "➕ Gửi: <code>/addcat Tên chuyên mục</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "editcat":
                await query.edit_message_text(
                    "✏️ Gửi: <code>/editcat ID Tên mới</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "delcat":
                await query.edit_message_text(
                    "🗑 Gửi: <code>/delcat ID</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "addprod":
                await query.edit_message_text(
                    "➕ Gửi:\n<code>/addprod CAT_ID | Tên SP | Giá | Kho | Nội dung giao</code>\n"
                    "Ví dụ:\n<code>/addprod 1 | Acc VIP | 99000 | 10 | Thông tin giao hàng</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "editprod":
                await query.edit_message_text(
                    "✏️ Gửi:\n<code>/editprod PROD_ID | Tên SP | Giá | Kho | Nội dung giao</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "delprod":
                await query.edit_message_text(
                    "🗑 Gửi: <code>/delprod PROD_ID</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "addcoupon":
                await query.edit_message_text(
                    "🏷 Gửi:\n"
                    "<code>/coupon CODE | số_tiền_giảm | %_giảm | all/PROD_ID | đơn_tối_thiểu | số_lần_dùng</code>\n"
                    "Ví dụ giảm 10% toàn bộ:\n"
                    "<code>/coupon SALE10 | 0 | 10 | all | 0 | 0</code>\n"
                    "Ví dụ giảm 20000 cho SP id=5:\n"
                    "<code>/coupon GIAM20K | 20000 | 0 | 5 | 0 | 100</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "delcoupon":
                await query.edit_message_text(
                    "🚫 Gửi: <code>/couponoff CODE</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "setcomm":
                await query.edit_message_text(
                    "💸 Gửi: <code>/setcomm USER_ID PHẦN_TRĂM</code>\n"
                    "Ví dụ: <code>/setcomm 123456789 10</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            elif action == "broadcast":
                await query.edit_message_text(
                    "📣 Gửi: <code>/broadcast Nội dung</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_keyboard()
                )
            else:
                await query.edit_message_text(
                    "⚠️ Không hỗ trợ",
                    reply_markup=admin_keyboard()
                )

    async def on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        upsert_user(user)
        text = (update.message.text or "").strip()

        if context.user_data.get("waiting_deposit_amount"):
            context.user_data["waiting_deposit_amount"] = False
            amount = safe_int(text, 0)
            if amount <= 0:
                await update.message.reply_text(
                    "❌ Số tiền không hợp lệ",
                    reply_markup=user_main_keyboard(user.id)
                )
                return
            if not self.cfg.vietqr_stk or not self.cfg.vietqr_ctk or not self.cfg.vietqr_bank_id:
                await update.message.reply_text(
                    "❌ Admin chưa cấu hình VietQR",
                    reply_markup=user_main_keyboard(user.id)
                )
                return

            add_info = f"Napid {user.id}"
            qr_url = vietqr_image_url(
                bank_id=self.cfg.vietqr_bank_id,
                account_no=self.cfg.vietqr_stk,
                template=self.cfg.vietqr_template or DEFAULT_VIETQR_TEMPLATE,
                amount=amount,
                add_info=add_info,
                account_name=self.cfg.vietqr_ctk,
            )
            msg = (
                "💳 <b>Nạp tiền</b>\n"
                f"✅ Nội dung chuyển khoản: <code>{add_info}</code>\n"
                f"💰 Số tiền: <b>{amount:,} VND</b>\n\n"
                "📌 Quét mã QR để chuyển khoản đúng nội dung.\n"
                f"🔗 Mã QR: {qr_url}"
            )
            await update.message.reply_text(
                msg,
                parse_mode=ParseMode.HTML,
                reply_markup=user_main_keyboard(user.id)
            )
            return

        if context.user_data.get("waiting_coupon"):
            context.user_data["waiting_coupon"] = False
            code = text.upper()
            await self.finalize_purchase(user.id, code, update.message, context)
            return

        await update.message.reply_text(
            "Chọn chức năng trong menu nhé.",
            reply_markup=user_main_keyboard(user.id)
        )

    async def finalize_purchase(self, user_id: int, coupon_code: Optional[str], message, context: ContextTypes.DEFAULT_TYPE):
        cache = self._buy_cache.get(user_id)
        if not cache:
            await message.reply_text(
                "❌ Không có giao dịch đang chờ",
                reply_markup=user_main_keyboard(user_id)
            )
            return

        pid = cache.get("product_id")
        product = get_product(pid)
        if not product:
            await message.reply_text(
                "❌ Không tìm thấy sản phẩm",
                reply_markup=user_main_keyboard(user_id)
            )
            return

        if int(product["stock"] or 0) <= 0:
            await message.reply_text(
                "❌ Hết hàng",
                reply_markup=user_main_keyboard(user_id)
            )
            return

        price = int(product["price"])
        discount = 0
        applied_code = None

        if coupon_code:
            coupon = get_coupon(coupon_code)
            if not coupon:
                await message.reply_text(
                    "❌ Mã giảm giá không hợp lệ. Tiếp tục mua không giảm.",
                    reply_markup=user_main_keyboard(user_id)
                )
            else:
                max_uses = int(coupon["max_uses"] or 0)
                used = int(coupon["used_count"] or 0)
                if max_uses > 0 and used >= max_uses:
                    await message.reply_text(
                        "❌ Mã đã hết lượt dùng. Tiếp tục mua không giảm.",
                        reply_markup=user_main_keyboard(user_id)
                    )
                else:
                    min_order = int(coupon["min_order"] or 0)
                    if price < min_order:
                        await message.reply_text(
                            f"❌ Đơn hàng tối thiểu {min_order:,} VND. Tiếp tục mua không giảm.",
                            reply_markup=user_main_keyboard(user_id)
                        )
                    else:
                        apply_pid = coupon["apply_product_id"]
                        if apply_pid is not None and int(apply_pid) != int(pid):
                            await message.reply_text(
                                "❌ Mã không áp dụng cho sản phẩm này. Tiếp tục mua không giảm.",
                                reply_markup=user_main_keyboard(user_id)
                            )
                        else:
                            damt = int(coupon["discount_amount"] or 0)
                            dpct = int(coupon["discount_percent"] or 0)
                            if dpct > 0:
                                discount = (price * dpct) // 100
                            else:
                                discount = damt
                            discount = max(0, min(discount, price))
                            applied_code = coupon_code

        final_price = max(0, price - discount)
        balance = get_balance(user_id)

        if balance < final_price:
            await message.reply_text(
                f"❌ Số dư không đủ.\n💰 Số dư: {balance:,} VND\n🧾 Cần: {final_price:,} VND\n👉 Hãy nạp tiền.",
                reply_markup=user_main_keyboard(user_id)
            )
            return

        if not subtract_balance(user_id, final_price):
            await message.reply_text(
                "❌ Trừ tiền thất bại. Thử lại.",
                reply_markup=user_main_keyboard(user_id)
            )
            return

        if not decrement_stock(pid):
            add_balance(user_id, final_price)
            await message.reply_text(
                "❌ Hết hàng (vừa có người mua trước). Tiền đã hoàn lại.",
                reply_markup=user_main_keyboard(user_id)
            )
            return

        order_id = create_order(
            user_id=user_id,
            product_id=pid,
            price=price,
            discount=discount,
            final_price=final_price,
            coupon_code=applied_code,
            status="PAID",
        )

        if applied_code:
            mark_coupon_used(applied_code)

        user_data = get_user(user_id)
        ref_by = user_data["ref_by"] if user_data else None
        if ref_by:
            percent = get_aff_percent(int(ref_by))
            earn = (final_price * percent) // 100
            if earn > 0:
                add_balance(int(ref_by), earn)
                add_aff_earning(int(ref_by), user_id, order_id, earn)
                try:
                    await context.bot.send_message(
                        chat_id=int(ref_by),
                        text=f"🎉 Bạn nhận hoa hồng {earn:,} VND từ đơn #{order_id}"
                    )
                except Exception:
                    pass

        deliver_text = (product["deliver_text"] or "").strip()
        if not deliver_text:
            deliver_text = "✅ Đơn hàng đã thanh toán. Admin sẽ giao nội dung sau."

        await message.reply_text(
            "✅ <b>Mua thành công</b>\n"
            f"🧾 Đơn: <b>#{order_id}</b>\n"
            f"🛒 Sản phẩm: <b>{product['name']}</b>\n"
            f"💵 Giá: <b>{price:,} VND</b>\n"
            f"🏷 Giảm: <b>{discount:,} VND</b>\n"
            f"✅ Thanh toán: <b>{final_price:,} VND</b>\n\n"
            f"📦 <b>Nội dung giao:</b>\n{deliver_text}",
            parse_mode=ParseMode.HTML,
            reply_markup=user_main_keyboard(user_id)
        )

        if int(self.cfg.admin_id or 0) > 0:
            try:
                await context.bot.send_message(
                    chat_id=int(self.cfg.admin_id),
                    text=f"🛎 Đơn mới #{order_id}\nUser: {user_id}\nSP: {product['name']}\nThanh toán: {final_price:,} VND\nMã: {applied_code or 'không'}"
                )
            except Exception:
                pass

        self._buy_cache.pop(user_id, None)

    def poll_bank_and_credit(self):
        if not self.cfg.bank_v3_password or not self.cfg.bank_v3_stk or not self.cfg.bank_v3_token:
            return

        try:
            url = build_sieuthicode_url(
                self.cfg.bank_v3_name,
                self.cfg.bank_v3_password,
                self.cfg.bank_v3_stk,
                self.cfg.bank_v3_token
            )

            response = requests.get(url, timeout=25)
            data = response.json()

            transactions = data.get("transactions", []) or []
            if transactions:
                self.log(f"Tìm thấy {len(transactions)} giao dịch")

            for tx in transactions:
                tx_type = str(tx.get("type", "")).upper().strip()
                if tx_type != "IN":
                    continue

                transaction_id = str(tx.get("transactionID", "")).strip()
                amount = safe_int(tx.get("amount", 0), 0)
                description = str(tx.get("description", "") or "")

                if not transaction_id or amount <= 0:
                    continue

                if bank_tx_seen(transaction_id):
                    continue

                mark_bank_tx_seen(transaction_id)

                user_id = extract_napid(description)
                if user_id <= 0:
                    continue

                add_balance(user_id, amount)
                create_deposit(user_id, amount, description, transaction_id, "SUCCESS")
                self.log(f"Nạp tiền: user={user_id} amount={amount} tid={transaction_id}")

                if self._app and self._bot_loop:
                    asyncio.run_coroutine_threadsafe(
                        self.notify_deposit(user_id, amount, transaction_id),
                        self._bot_loop
                    )

        except Exception as e:
            self.log(f"Lỗi poll ngân hàng: {e}")

    async def notify_deposit(self, user_id: int, amount: int, transaction_id: str):
        try:
            await self._app.bot.send_message(
                chat_id=user_id,
                text=f"✅ Nạp thành công {amount:,} VND\n🧾 Mã GD: {transaction_id}"
            )
        except Exception:
            pass

        try:
            admin_id = int(self.cfg.admin_id or 0)
            if admin_id > 0:
                await self._app.bot.send_message(
                    chat_id=admin_id,
                    text=f"💳 Nạp mới\nUser: {user_id}\nTiền: {amount:,} VND\nMã GD: {transaction_id}"
                )
        except Exception:
            pass

    def bank_loop(self):
        self.log("Luồng poll ngân hàng đã bắt đầu")
        while not self._stop_event.is_set():
            try:
                self.poll_bank_and_credit()
            except Exception as e:
                self.log(f"Lỗi luồng ngân hàng: {e}")
            interval = max(5, int(self.cfg.poll_interval or 15))
            self._stop_event.wait(interval)
        self.log("Luồng poll ngân hàng đã dừng")

    def build_application(self) -> Application:
        app = Application.builder().token(self.cfg.bot_token).build()

        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler("checkadmin", self.cmd_checkadmin))
        app.add_handler(CommandHandler("addcat", self.cmd_addcat))
        app.add_handler(CommandHandler("editcat", self.cmd_editcat))
        app.add_handler(CommandHandler("delcat", self.cmd_delcat))
        app.add_handler(CommandHandler("addprod", self.cmd_addprod))
        app.add_handler(CommandHandler("editprod", self.cmd_editprod))
        app.add_handler(CommandHandler("delprod", self.cmd_delprod))
        app.add_handler(CommandHandler("coupon", self.cmd_coupon))
        app.add_handler(CommandHandler("couponoff", self.cmd_couponoff))
        app.add_handler(CommandHandler("setcomm", self.cmd_setcomm))
        app.add_handler(CommandHandler("broadcast", self.cmd_broadcast))
        app.add_handler(CallbackQueryHandler(self.callback_handler))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_message))

        return app

    def bot_thread_main(self):
        try:
            asyncio.set_event_loop(asyncio.new_event_loop())
            loop = asyncio.get_event_loop()
            self._bot_loop = loop

            self._app = self.build_application()
            self.log("Bot đang khởi động...")

            async def runner():
                await self._app.initialize()
                await self._app.start()

                try:
                    me = await self._app.bot.get_me()
                    self._bot_username = me.username
                    self.log(f"Bot username: @{self._bot_username}")
                except Exception:
                    pass

                await self._app.updater.start_polling(drop_pending_updates=True)

                while not self._stop_event.is_set():
                    await asyncio.sleep(0.5)

                await self._app.updater.stop()
                await self._app.stop()
                await self._app.shutdown()

            loop.run_until_complete(runner())
            self.log("Bot đã dừng")

        except Exception as e:
            self.log(f"Lỗi bot thread: {e}")

    def start(self):
        if not self.cfg.bot_token:
            raise RuntimeError("Chưa nhập BOT TOKEN")
        if int(self.cfg.admin_id or 0) <= 0:
            raise RuntimeError("Chưa nhập ADMIN ID")

        self._stop_event.clear()

        self._bot_thread = threading.Thread(target=self.bot_thread_main, daemon=True)
        self._bot_thread.start()

        self._bank_thread = threading.Thread(target=self.bank_loop, daemon=True)
        self._bank_thread.start()

        self.log("✅ Đã khởi động Bot + Poll ngân hàng.")

    def stop(self):
        self._stop_event.set()
        self.log("⛔ Đang dừng...")

if __name__ == "__main__":
    init_db()
    
    # Tạo file config mẫu nếu chưa có
    if not os.path.exists(CONFIG_FILE):
        sample_config = BotConfig(
            admin_id=8012585180,
            bot_token="NHAP_BOT_TOKEN_CUA_BAN",
            vietqr_stk="NHAP_SO_TAI_KHOAN",
            vietqr_ctk="NHAP_TEN_CHU_TAI_KHOAN",
            bank_v3_password="NHAP_PASSWORD_API",
            bank_v3_stk="NHAP_STK_API",
            bank_v3_token="NHAP_TOKEN_API"
        )
        save_config(sample_config)
        print(f"✅ Đã tạo file config mẫu: {CONFIG_FILE}")
        print("Vui lòng chỉnh sửa file config và chạy lại!")
        exit(0)
    
    runner = BotRunner()
    try:
        runner.start()
        print("Bot đang chạy... Nhấn Ctrl+C để dừng")
        
        # Giữ chương trình chạy
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nĐang dừng bot...")
        runner.stop()
        time.sleep(2)
        print("Bot đã dừng")
    except Exception as e:
        print(f"Lỗi: {e}")
        runner.stop()
