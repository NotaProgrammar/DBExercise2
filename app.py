import hashlib
import os
from datetime import datetime, date
from functools import wraps

import psycopg2
from psycopg2 import Error
from dotenv import load_dotenv
from flask import Flask, request
import telebot
from telebot import types

load_dotenv()

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DB_URI = os.environ.get("DB_URI", "").strip()
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()

bot = telebot.TeleBot(BOT_TOKEN or "MISSING_TOKEN", threaded=False)

app = Flask(__name__)

# In-memory session and workflow state keyed by Telegram chat_id
user_sessions = {}
user_states = {}
_tables_initialized = False


def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def get_db_connection():
    if not DB_URI:
        print("Database connection error: DB_URI is not set.")
        return None
    try:
        return psycopg2.connect(DB_URI)
    except Error as e:
        print(f"Database connection error: {e}")
        return None


def get_logged_in_user_id(chat_id: int):
    return user_sessions.get(chat_id)


def login_required(func):
    @wraps(func)
    def wrapper(message, *args, **kwargs):
        user_id = get_logged_in_user_id(message.chat.id)
        if not user_id:
            bot.send_message(
                message.chat.id,
                "Please log in or register first.",
                reply_markup=auth_menu(),
            )
            return
        return func(message, *args, **kwargs)

    return wrapper


def create_tables():
    global _tables_initialized
    if _tables_initialized:
        return
    conn = get_db_connection()
    if conn is None:
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                username VARCHAR(50) UNIQUE NOT NULL,
                national_id VARCHAR(20) UNIQUE NOT NULL,
                pass_hash VARCHAR(255) NOT NULL,
                phone_number VARCHAR(11),
                address TEXT NOT NULL,
                registeration_date DATE DEFAULT CURRENT_DATE,
                name VARCHAR(50) NOT NULL,
                last_name VARCHAR(50) NOT NULL,
                main_wallet_balance INT NOT NULL DEFAULT 0,
                blocked_wallet_balance INT NOT NULL DEFAULT 0,
                CHECK (national_id ~ '^[0-9]+$'),
                CHECK (phone_number ~ '^[0-9]+$')
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS bookshelves (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                owner INT NOT NULL,
                name VARCHAR(50) NOT NULL,
                description TEXT,
                creation_date DATE DEFAULT CURRENT_DATE,
                FOREIGN KEY (owner) REFERENCES users(id)
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS books (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                title VARCHAR(300) NOT NULL,
                sub_title TEXT,
                page_num INT,
                vol_num INT,
                description TEXT,
                pub_year INT,
                borrowing_status VARCHAR(30) NOT NULL,
                cover_type VARCHAR(30),
                topic VARCHAR(100),
                borrowing_price INT DEFAULT 0,
                borrowing_score INT DEFAULT 0,
                blocked_cash INT DEFAULT 0,
                publisher_1 VARCHAR(100) NOT NULL,
                publisher_2 VARCHAR(100),
                bookshelf_id INT NOT NULL,
                FOREIGN KEY (bookshelf_id) REFERENCES bookshelves(id)
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS book_authors (
                book_id INT REFERENCES books(id),
                author_name VARCHAR(100),
                author_last_name VARCHAR(100),
                author_role VARCHAR(100),
                PRIMARY KEY (book_id, author_name, author_last_name)
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS borrowing_request (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                borrowing_status VARCHAR(30) NOT NULL,
                request_time TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                book_id INT NOT NULL REFERENCES books(id),
                applicant_id INT NOT NULL REFERENCES users(id),
                owner_id INT NOT NULL REFERENCES users(id)
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS chats (
                request_id INT REFERENCES borrowing_request(id) PRIMARY KEY,
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                chat_id INT REFERENCES chats(request_id),
                send_time TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                content TEXT NOT NULL,
                sender_id INT REFERENCES users(id)
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS borrowings (
                request_id INT REFERENCES borrowing_request(id) PRIMARY KEY,
                borrowing_time TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                appointed_returning_date DATE NOT NULL,
                returning_date DATE,
                status_after_returning VARCHAR(100) NOT NULL,
                appointed_price INT DEFAULT 0,
                returning_status VARCHAR(100) NOT NULL,
                blocked_cash INT DEFAULT 0
            );
        """)
        conn.commit()
        cur.close()
        _tables_initialized = True
    except Error as e:
        print(f"Table creation error: {e}")
    finally:
        conn.close()


def auth_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        types.KeyboardButton("Register"),
        types.KeyboardButton("Login"),
    )
    return markup


def main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        types.KeyboardButton("Create Bookshelf"),
        types.KeyboardButton("My Bookshelves"),
        types.KeyboardButton("Add Book"),
        types.KeyboardButton("Search Books"),
        types.KeyboardButton("Request Book"),
        types.KeyboardButton("Incoming Requests"),
        types.KeyboardButton("Open Chats"),
        types.KeyboardButton("Borrowed Books"),
        types.KeyboardButton("Return Book"),
        types.KeyboardButton("Logout"),
    )
    return markup


def set_state(chat_id: int, step: str, data: dict = None):
    user_states[chat_id] = {"step": step, "data": data or {}}


def clear_state(chat_id: int):
    user_states.pop(chat_id, None)


@bot.message_handler(commands=["start", "menu"])
def start_handler(message):
    chat_id = message.chat.id
    clear_state(chat_id)
    if get_logged_in_user_id(chat_id):
        bot.send_message(chat_id, "Main Menu:", reply_markup=main_menu())
    else:
        bot.send_message(
            chat_id,
            "Welcome to the Peer Book Sharing Bot. Please register or log in.",
            reply_markup=auth_menu(),
        )


@bot.message_handler(func=lambda m: m.text == "Logout")
@login_required
def logout_handler(message):
    chat_id = message.chat.id
    user_sessions.pop(chat_id, None)
    clear_state(chat_id)
    bot.send_message(message.chat.id, "Logged out.", reply_markup=auth_menu())


# 1. User registration
@bot.message_handler(func=lambda m: m.text == "Register")
def register_start(message):
    chat_id = message.chat.id
    set_state(chat_id, "reg_username")
    bot.send_message(chat_id, "Enter username:", reply_markup=types.ReplyKeyboardRemove())


@bot.message_handler(func=lambda m: m.text == "Login")
def login_start(message):
    chat_id = message.chat.id
    set_state(chat_id, "login_username")
    bot.send_message(chat_id, "Enter username:", reply_markup=types.ReplyKeyboardRemove())


# 2. Create bookshelf
@bot.message_handler(func=lambda m: m.text == "Create Bookshelf")
@login_required
def create_bookshelf_start(message):
    chat_id = message.chat.id
    set_state(chat_id, "shelf_name")
    bot.send_message(chat_id, "Enter bookshelf name:")


@bot.message_handler(func=lambda m: m.text == "My Bookshelves")
@login_required
def my_bookshelves_handler(message):
    chat_id = message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    conn = get_db_connection()
    if not conn:
        bot.send_message(chat_id, "Database error.")
        return
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT bs.id, bs.name, COALESCE(bs.description, ''), COUNT(b.id)
            FROM bookshelves bs
            LEFT JOIN books b ON b.bookshelf_id = bs.id
            WHERE bs.owner = %s
            GROUP BY bs.id, bs.name, bs.description
            ORDER BY bs.id
            """,
            (user_id,),
        )
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not rows:
        bot.send_message(chat_id, "You have no bookshelves yet.", reply_markup=main_menu())
        return

    lines = ["Your Bookshelves:"]
    for sid, name, desc, book_count in rows:
        desc_part = f" - {desc}" if desc else ""
        lines.append(f"[{sid}] {name}{desc_part} ({book_count} book(s))")
    bot.send_message(chat_id, "\n".join(lines), reply_markup=main_menu())


# 3 & 16. Add book + multiple authors (bookshelf selection via buttons)
@bot.message_handler(func=lambda m: m.text == "Add Book")
@login_required
def add_book_start(message):
    chat_id = message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    conn = get_db_connection()
    if not conn:
        bot.send_message(chat_id, "Database error.")
        return
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, name FROM bookshelves WHERE owner = %s ORDER BY id",
            (user_id,),
        )
        shelves = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not shelves:
        bot.send_message(
            chat_id,
            "You have no bookshelves. Create one first.",
            reply_markup=main_menu(),
        )
        return

    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True, row_width=1)
    shelf_map = {}
    for sid, sname in shelves:
        label = f"[{sid}] {sname}"
        shelf_map[label] = sid
        markup.add(types.KeyboardButton(label))
    markup.add(types.KeyboardButton("Cancel"))

    set_state(chat_id, "book_shelf_select", {"shelf_map": shelf_map})
    bot.send_message(chat_id, "Select a bookshelf:", reply_markup=markup)


# 4. Search other users' books (JOIN books, bookshelves, users)
@bot.message_handler(func=lambda m: m.text == "Search Books")
@login_required
def search_books_start(message):
    chat_id = message.chat.id
    set_state(chat_id, "search_keyword")
    bot.send_message(chat_id, "Enter keyword to search book title or topic:")


# 5. Request book (not own book)
@bot.message_handler(func=lambda m: m.text == "Request Book")
@login_required
def request_book_start(message):
    chat_id = message.chat.id
    set_state(chat_id, "req_book_id")
    bot.send_message(chat_id, "Enter the book ID you want to borrow:")


# 6 & 7. Incoming requests & approve to enter chat
@bot.message_handler(func=lambda m: m.text == "Incoming Requests")
@login_required
def incoming_requests_handler(message):
    chat_id = message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    conn = get_db_connection()
    if not conn:
        bot.send_message(chat_id, "Database error.")
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT br.id, b.title, u.username, br.borrowing_status, br.request_time
            FROM borrowing_request br
            JOIN books b ON br.book_id = b.id
            JOIN users u ON br.applicant_id = u.id
            WHERE br.owner_id = %s
            ORDER BY br.request_time DESC
        """, (user_id,))
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not rows:
        bot.send_message(chat_id, "No incoming requests.")
        return

    for req_id, title, applicant, status, req_time in rows:
        markup = types.InlineKeyboardMarkup()
        if status == "PENDING":
            markup.add(
                types.InlineKeyboardButton("Approve & Open Chat", callback_data=f"approve_chat:{req_id}"),
                types.InlineKeyboardButton("Reject", callback_data=f"reject_req:{req_id}"),
            )
        bot.send_message(
            chat_id,
            f"Request #{req_id}\nBook: {title}\nApplicant: {applicant}\nStatus: {status}\nTime: {req_time}",
            reply_markup=markup if status == "PENDING" else None,
        )


# 8. Open chats list
@bot.message_handler(func=lambda m: m.text == "Open Chats")
@login_required
def open_chats_handler(message):
    chat_id = message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    conn = get_db_connection()
    if not conn:
        bot.send_message(chat_id, "Database error.")
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT c.request_id, b.title, br.owner_id, br.applicant_id, br.borrowing_status,
                   u_owner.username, u_app.username
            FROM chats c
            JOIN borrowing_request br ON c.request_id = br.id
            JOIN books b ON br.book_id = b.id
            JOIN users u_owner ON br.owner_id = u_owner.id
            JOIN users u_app ON br.applicant_id = u_app.id
            WHERE br.owner_id = %s OR br.applicant_id = %s
            ORDER BY c.created_at DESC
        """, (user_id, user_id))
        chats = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not chats:
        bot.send_message(chat_id, "No open chats.")
        return

    for req_id, title, owner_id, app_id, status, owner_name, app_name in chats:
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton("Enter Chat", callback_data=f"enter_chat:{req_id}"),
            types.InlineKeyboardButton("View Messages", callback_data=f"view_msgs:{req_id}"),
        )
        if owner_id == user_id and status in ("CHAT_OPEN", "PENDING"):
            markup.add(
                types.InlineKeyboardButton("Final Approve (Set Return Date)", callback_data=f"final_approve:{req_id}"),
                types.InlineKeyboardButton("Final Reject", callback_data=f"final_reject:{req_id}"),
            )
        bot.send_message(
            chat_id,
            f"Chat #{req_id} | Book: {title}\nOwner: {owner_name} | Applicant: {app_name}\nStatus: {status}",
            reply_markup=markup,
        )


# 12. Borrowed books with remaining / overdue days
@bot.message_handler(func=lambda m: m.text == "Borrowed Books")
@login_required
def borrowed_books_handler(message):
    chat_id = message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    conn = get_db_connection()
    if not conn:
        bot.send_message(chat_id, "Database error.")
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT br.id, b.title, u.username, br.appointed_returning_date, br.returning_date, br.returning_status
            FROM borrowings br
            JOIN borrowing_request req ON br.request_id = req.id
            JOIN books b ON req.book_id = b.id
            JOIN users u ON req.owner_id = u.id
            WHERE req.applicant_id = %s
            ORDER BY br.borrowing_time DESC
        """, (user_id,))
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not rows:
        bot.send_message(chat_id, "No borrowed books found.")
        return

    today = date.today()
    lines = ["Borrowed Books:"]
    for req_id, title, owner_name, due_dt, ret_dt, ret_status in rows:
        if ret_dt is not None:
            timing = f"Returned on {ret_dt}"
        else:
            delta_days = (due_dt - today).days
            if delta_days >= 0:
                timing = f"Remaining: {delta_days} day(s)"
            else:
                timing = f"Overdue by: {abs(delta_days)} day(s)"
        lines.append(
            f"- Request #{req_id} | {title} | Owner: {owner_name} | Due: {due_dt} | {timing} | Status: {ret_status}"
        )
    bot.send_message(chat_id, "\n".join(lines))


# 13. Owner marks borrowing as returned
@bot.message_handler(func=lambda m: m.text == "Return Book")
@login_required
def return_book_start(message):
    chat_id = message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    conn = get_db_connection()
    if not conn:
        bot.send_message(chat_id, "Database error.")
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT br.request_id, b.title, u.username, br.appointed_returning_date
            FROM borrowings br
            JOIN borrowing_request req ON br.request_id = req.id
            JOIN books b ON req.book_id = b.id
            JOIN users u ON req.applicant_id = u.id
            WHERE req.owner_id = %s AND br.returning_date IS NULL
            ORDER BY br.borrowing_time DESC
        """, (user_id,))
        active = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not active:
        bot.send_message(chat_id, "No active borrowings to return.")
        return

    for req_id, title, borrower, due_dt in active:
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("Mark as Returned", callback_data=f"mark_returned:{req_id}"))
        bot.send_message(
            chat_id,
            f"Request #{req_id} | Book: {title} | Borrower: {borrower} | Due: {due_dt}",
            reply_markup=markup,
        )


@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call):
    chat_id = call.message.chat.id
    user_id = get_logged_in_user_id(chat_id)
    if not user_id:
        bot.answer_callback_query(call.id, "Please log in first.")
        return

    data = call.data
    action, raw_id = data.split(":", 1)
    req_id = int(raw_id)

    conn = get_db_connection()
    if not conn:
        bot.answer_callback_query(call.id, "Database error.")
        return

    try:
        cur = conn.cursor()

        if action == "approve_chat":
            cur.execute("""
                UPDATE borrowing_request
                SET borrowing_status = 'CHAT_OPEN'
                WHERE id = %s AND owner_id = %s
                RETURNING applicant_id, book_id
            """, (req_id, user_id))
            res = cur.fetchone()
            if not res:
                bot.answer_callback_query(call.id, "Unauthorized or not found.")
                return
            cur.execute("""
                INSERT INTO chats (request_id)
                VALUES (%s)
                ON CONFLICT (request_id) DO NOTHING
            """, (req_id,))
            conn.commit()
            bot.answer_callback_query(call.id, "Chat opened.")
            bot.send_message(chat_id, f"Chat #{req_id} is now open.")

        elif action == "reject_req":
            cur.execute("""
                UPDATE borrowing_request
                SET borrowing_status = 'REJECTED'
                WHERE id = %s AND owner_id = %s
            """, (req_id, user_id))
            conn.commit()
            bot.answer_callback_query(call.id, "Request rejected.")
            bot.send_message(chat_id, f"Request #{req_id} rejected.")

        elif action == "enter_chat":
            cur.execute("""
                SELECT 1 FROM borrowing_request
                WHERE id = %s AND (owner_id = %s OR applicant_id = %s)
            """, (req_id, user_id, user_id))
            if not cur.fetchone():
                bot.answer_callback_query(call.id, "Access denied.")
                return
            set_state(chat_id, "in_chat", {"chat_id": req_id})
            bot.answer_callback_query(call.id, "Entered chat.")
            bot.send_message(chat_id, f"Chat #{req_id} active. Send a message or type /menu to exit.")

        elif action == "view_msgs":
            cur.execute("""
                SELECT m.content, m.send_time, u.username
                FROM messages m
                JOIN borrowing_request br ON m.chat_id = br.id
                JOIN users u ON m.sender_id = u.id
                WHERE m.chat_id = %s AND (br.owner_id = %s OR br.applicant_id = %s)
                ORDER BY m.send_time ASC
            """, (req_id, user_id, user_id))
            msgs = cur.fetchall()
            if not msgs:
                bot.send_message(chat_id, f"No messages in chat #{req_id}.")
            else:
                text = "\n".join(f"[{t.strftime('%Y-%m-%d %H:%M')}] {u}: {c}" for c, t, u in msgs)
                bot.send_message(chat_id, text[:4000])
            bot.answer_callback_query(call.id)

        elif action == "final_approve":
            cur.execute("SELECT book_id FROM borrowing_request WHERE id = %s AND owner_id = %s", (req_id, user_id))
            row = cur.fetchone()
            if not row:
                bot.answer_callback_query(call.id, "Unauthorized.")
                return
            set_state(chat_id, "final_due_date", {"req_id": req_id, "book_id": row[0]})
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, "Enter appointed return date (YYYY-MM-DD):")

        elif action == "final_reject":
            cur.execute("""
                UPDATE borrowing_request
                SET borrowing_status = 'REJECTED'
                WHERE id = %s AND owner_id = %s
            """, (req_id, user_id))
            conn.commit()
            bot.answer_callback_query(call.id, "Final request rejected.")
            bot.send_message(chat_id, f"Request #{req_id} finally rejected.")

        elif action == "mark_returned":
            cur.execute("""
                SELECT br.book_id
                FROM borrowing_request br
                JOIN borrowings bw ON br.id = bw.request_id
                WHERE br.id = %s AND br.owner_id = %s AND bw.returning_date IS NULL
            """, (req_id, user_id))
            row = cur.fetchone()
            if not row:
                bot.answer_callback_query(call.id, "Not found or already returned.")
                return
            book_id = row[0]
            cur.execute("""
                UPDATE borrowings
                SET returning_date = CURRENT_DATE,
                    returning_status = 'RETURNED',
                    status_after_returning = 'OK',
                    appointed_price = 0,
                    blocked_cash = 0
                WHERE request_id = %s
            """, (req_id,))
            cur.execute("""
                UPDATE borrowing_request
                SET borrowing_status = 'RETURNED'
                WHERE id = %s
            """, (req_id,))
            cur.execute("""
                UPDATE books
                SET borrowing_status = 'AVAILABLE',
                    borrowing_price = 0,
                    borrowing_score = 0,
                    blocked_cash = 0
                WHERE id = %s
            """, (book_id,))
            conn.commit()
            bot.answer_callback_query(call.id, "Marked as returned.")
            bot.send_message(chat_id, f"Borrowing #{req_id} marked as returned.")

        cur.close()
    except Error as e:
        conn.rollback()
        bot.send_message(chat_id, f"Error: {e}")
    finally:
        conn.close()


@bot.message_handler(func=lambda m: True)
def state_router(message):
    chat_id = message.chat.id
    state = user_states.get(chat_id)
    if not state:
        start_handler(message)
        return

    step = state["step"]
    data = state["data"]
    text = (message.text or "").strip()

    # Registration flow
    if step == "reg_username":
        data["username"] = text
        set_state(chat_id, "reg_national_id", data)
        bot.send_message(chat_id, "Enter national ID (digits only):")
    elif step == "reg_national_id":
        data["national_id"] = text
        set_state(chat_id, "reg_password", data)
        bot.send_message(chat_id, "Enter password:")
    elif step == "reg_password":
        data["pass_hash"] = hash_password(text)
        set_state(chat_id, "reg_phone", data)
        bot.send_message(chat_id, "Enter phone number (digits, max 11):")
    elif step == "reg_phone":
        data["phone_number"] = text
        set_state(chat_id, "reg_address", data)
        bot.send_message(chat_id, "Enter address:")
    elif step == "reg_address":
        data["address"] = text
        set_state(chat_id, "reg_name", data)
        bot.send_message(chat_id, "Enter first name:")
    elif step == "reg_name":
        data["name"] = text
        set_state(chat_id, "reg_last_name", data)
        bot.send_message(chat_id, "Enter last name:")
    elif step == "reg_last_name":
        data["last_name"] = text
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO users (
                    username, national_id, pass_hash, phone_number, address,
                    name, last_name, main_wallet_balance, blocked_wallet_balance
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 0)
                RETURNING id
            """, (
                data["username"], data["national_id"], data["pass_hash"],
                data["phone_number"], data["address"], data["name"], data["last_name"],
            ))
            user_id = cur.fetchone()[0]
            conn.commit()
            cur.close()
            user_sessions[chat_id] = user_id
            clear_state(chat_id)
            bot.send_message(chat_id, f"Registered successfully! User ID: {user_id}", reply_markup=main_menu())
        except Error as e:
            conn.rollback()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Registration failed: {e}", reply_markup=auth_menu())
        finally:
            conn.close()

    # Login flow
    elif step == "login_username":
        data["username"] = text
        set_state(chat_id, "login_password", data)
        bot.send_message(chat_id, "Enter password:")
    elif step == "login_password":
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT id FROM users WHERE username = %s AND pass_hash = %s",
                (data["username"], hash_password(text)),
            )
            row = cur.fetchone()
            cur.close()
        finally:
            conn.close()
        clear_state(chat_id)
        if row:
            user_sessions[chat_id] = row[0]
            bot.send_message(chat_id, "Login successful.", reply_markup=main_menu())
        else:
            bot.send_message(chat_id, "Invalid credentials.", reply_markup=auth_menu())

    # Bookshelf flow
    elif step == "shelf_name":
        data["name"] = text
        set_state(chat_id, "shelf_desc", data)
        bot.send_message(chat_id, "Enter bookshelf description:")
    elif step == "shelf_desc":
        user_id = get_logged_in_user_id(chat_id)
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO bookshelves (owner, name, description)
                VALUES (%s, %s, %s)
                RETURNING id
            """, (user_id, data["name"], text))
            shelf_id = cur.fetchone()[0]
            conn.commit()
            cur.close()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Bookshelf created! ID: {shelf_id}", reply_markup=main_menu())
        except Error as e:
            conn.rollback()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Error: {e}", reply_markup=main_menu())
        finally:
            conn.close()

    # Add book flow
    elif step == "book_shelf_select":
        if text == "Cancel":
            clear_state(chat_id)
            bot.send_message(chat_id, "Cancelled.", reply_markup=main_menu())
            return

        shelf_map = data.get("shelf_map", {})
        if text not in shelf_map:
            bot.send_message(chat_id, "Please select a bookshelf from the keyboard or tap Cancel.")
            return

        data["bookshelf_id"] = shelf_map[text]
        data.pop("shelf_map", None)
        set_state(chat_id, "book_title", data)
        bot.send_message(chat_id, "Enter book title:", reply_markup=types.ReplyKeyboardRemove())
    elif step == "book_title":
        data["title"] = text
        set_state(chat_id, "book_publisher", data)
        bot.send_message(chat_id, "Enter primary publisher:")
    elif step == "book_publisher":
        data["publisher_1"] = text
        set_state(chat_id, "book_topic", data)
        bot.send_message(chat_id, "Enter topic:")
    elif step == "book_topic":
        data["topic"] = text
        set_state(chat_id, "book_author_count", data)
        bot.send_message(chat_id, "How many authors/contributors does this book have?")
    elif step == "book_author_count":
        if not text.isdigit() or int(text) < 1:
            bot.send_message(chat_id, "Enter a valid positive integer:")
            return
        data["author_count"] = int(text)
        data["authors"] = []
        data["current_author"] = 1
        set_state(chat_id, "author_first_name", data)
        bot.send_message(chat_id, "Author #1 first name:")
    elif step == "author_first_name":
        data["tmp_author_name"] = text
        set_state(chat_id, "author_last_name", data)
        bot.send_message(chat_id, f"Author #{data['current_author']} last name:")
    elif step == "author_last_name":
        data["tmp_author_last_name"] = text
        set_state(chat_id, "author_role", data)
        bot.send_message(chat_id, f"Author #{data['current_author']} role (e.g., author, translator, editor):")
    elif step == "author_role":
        data["authors"].append((data["tmp_author_name"], data["tmp_author_last_name"], text))
        if data["current_author"] < data["author_count"]:
            data["current_author"] += 1
            set_state(chat_id, "author_first_name", data)
            bot.send_message(chat_id, f"Author #{data['current_author']} first name:")
        else:
            user_id = get_logged_in_user_id(chat_id)
            conn = get_db_connection()
            if not conn:
                bot.send_message(chat_id, "Database error.")
                return
            try:
                cur = conn.cursor()
                cur.execute(
                    "SELECT 1 FROM bookshelves WHERE id = %s AND owner = %s",
                    (data["bookshelf_id"], user_id),
                )
                if not cur.fetchone():
                    conn.rollback()
                    clear_state(chat_id)
                    bot.send_message(chat_id, "Invalid bookshelf selection.", reply_markup=main_menu())
                    return

                cur.execute("""
                    INSERT INTO books (
                        title, borrowing_status, topic,
                        borrowing_price, borrowing_score, blocked_cash,
                        publisher_1, bookshelf_id
                    )
                    VALUES (%s, 'AVAILABLE', %s, 0, 0, 0, %s, %s)
                    RETURNING id
                """, (data["title"], data["topic"], data["publisher_1"], data["bookshelf_id"]))
                book_id = cur.fetchone()[0]
                for a_name, a_last, a_role in data["authors"]:
                    cur.execute("""
                        INSERT INTO book_authors (book_id, author_name, author_last_name, author_role)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (book_id, author_name, author_last_name) DO NOTHING
                    """, (book_id, a_name, a_last, a_role))
                conn.commit()
                cur.close()
                clear_state(chat_id)
                bot.send_message(chat_id, f"Book added! ID: {book_id}", reply_markup=main_menu())
            except Error as e:
                conn.rollback()
                clear_state(chat_id)
                bot.send_message(chat_id, f"Error adding book: {e}", reply_markup=main_menu())
            finally:
                conn.close()

    # Search other users' books
    elif step == "search_keyword":
        user_id = get_logged_in_user_id(chat_id)
        pattern = f"%{text}%"
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT b.id, b.title, b.topic, b.borrowing_status,
                       bs.name AS shelf_name, u.username AS owner_username
                FROM books b
                JOIN bookshelves bs ON b.bookshelf_id = bs.id
                JOIN users u ON bs.owner = u.id
                WHERE u.id <> %s
                  AND (b.title ILIKE %s OR COALESCE(b.topic, '') ILIKE %s)
                ORDER BY b.id DESC
            """, (user_id, pattern, pattern))
            rows = cur.fetchall()
            cur.close()
        finally:
            conn.close()
        clear_state(chat_id)
        if not rows:
            bot.send_message(chat_id, "No matching books found.", reply_markup=main_menu())
            return
        lines = ["Search Results:"]
        for bid, title, topic, status, shelf_name, owner_username in rows:
            lines.append(f"- ID {bid}: {title} | Topic: {topic} | Shelf: {shelf_name} | Owner: {owner_username} | {status}")
        bot.send_message(chat_id, "\n".join(lines), reply_markup=main_menu())

    # Request book
    elif step == "req_book_id":
        if not text.isdigit():
            bot.send_message(chat_id, "Book ID must be numeric:")
            return
        book_id = int(text)
        user_id = get_logged_in_user_id(chat_id)
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT bs.owner
                FROM books b
                JOIN bookshelves bs ON b.bookshelf_id = bs.id
                WHERE b.id = %s
            """, (book_id,))
            row = cur.fetchone()
            if not row:
                bot.send_message(chat_id, "Book not found.", reply_markup=main_menu())
                return
            owner_id = row[0]
            if owner_id == user_id:
                bot.send_message(chat_id, "You cannot request your own book.", reply_markup=main_menu())
                return
            cur.execute("""
                INSERT INTO borrowing_request (borrowing_status, book_id, applicant_id, owner_id)
                VALUES ('PENDING', %s, %s, %s)
                RETURNING id
            """, (book_id, user_id, owner_id))
            req_id = cur.fetchone()[0]
            conn.commit()
            cur.close()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Request #{req_id} submitted.", reply_markup=main_menu())
        except Error as e:
            conn.rollback()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Error: {e}", reply_markup=main_menu())
        finally:
            conn.close()

    # Chat message
    elif step == "in_chat":
        user_id = get_logged_in_user_id(chat_id)
        active_chat_id = data["chat_id"]
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO messages (chat_id, content, sender_id)
                VALUES (%s, %s, %s)
            """, (active_chat_id, text, user_id))
            conn.commit()
            cur.close()
            bot.send_message(chat_id, "Sent.")
        except Error as e:
            conn.rollback()
            bot.send_message(chat_id, f"Error sending message: {e}")
        finally:
            conn.close()

    # Final approval due date
    elif step == "final_due_date":
        try:
            due_dt = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            bot.send_message(chat_id, "Invalid date format. Use YYYY-MM-DD:")
            return
        req_id = data["req_id"]
        book_id = data["book_id"]
        conn = get_db_connection()
        if not conn:
            bot.send_message(chat_id, "Database error.")
            return
        try:
            cur = conn.cursor()
            cur.execute("""
                UPDATE borrowing_request
                SET borrowing_status = 'APPROVED'
                WHERE id = %s
            """, (req_id,))
            cur.execute("""
                INSERT INTO borrowings (
                    request_id, appointed_returning_date, returning_date,
                    status_after_returning, appointed_price, returning_status, blocked_cash
                )
                VALUES (%s, %s, NULL, 'PENDING', 0, 'BORROWED', 0)
                ON CONFLICT (request_id) DO NOTHING
            """, (req_id, due_dt))
            cur.execute("""
                UPDATE books
                SET borrowing_status = 'BORROWED',
                    borrowing_price = 0,
                    borrowing_score = 0,
                    blocked_cash = 0
                WHERE id = %s
            """, (book_id,))
            conn.commit()
            cur.close()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Borrowing approved. Due date: {due_dt}", reply_markup=main_menu())
        except Error as e:
            conn.rollback()
            clear_state(chat_id)
            bot.send_message(chat_id, f"Error: {e}", reply_markup=main_menu())
        finally:
            conn.close()


@app.get("/")
def healthcheck():
    return "OK", 200


@app.post("/webhook")
def telegram_webhook():
    if not BOT_TOKEN:
        return "BOT_TOKEN is not configured", 500
    if WEBHOOK_SECRET:
        header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if header_secret != WEBHOOK_SECRET:
            return "Forbidden", 403

    json_str = request.get_data().decode("utf-8")
    update = types.Update.de_json(json_str)
    bot.process_new_updates([update])
    return "OK", 200
