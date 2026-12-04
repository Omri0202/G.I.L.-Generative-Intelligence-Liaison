"""
mac/accounts.py — the sign-in account on a Mac (the Mac side of auth.py's login window).

The Windows app ships a built-in default account; a Mac never does. The first run asks the person to choose
their own name and password, which are kept (the password only as a bcrypt hash — never readable) in the
same small database auth.py uses, so face sign-in, the password fallback and every other part see one account.
"""

from __future__ import annotations

COMMON = {"password", "password1", "12345678", "123456789", "qwertyuiop", "qwerty123", "iloveyou", "11111111",
          "00000000", "abcd1234", "gill2024", "letmein1", "welcome1", "admin123"}
MIN_LENGTH = 8


def password_problem(password: str, username: str = "") -> str:
    """'' if the password is fine, otherwise one plain sentence about what to change."""
    pw = password or ""
    if len(pw) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if pw.lower() in COMMON:
        return "That one is on every list of easy-to-guess passwords. Choose something of your own."
    if username and pw.lower() == username.strip().lower():
        return "The password can't be the same as your name."
    if len(set(pw)) < 4:
        return "That has too few different characters. Mix letters and numbers."
    return ""


def _auth():
    import auth
    auth.initialize_database()
    return auth


def usernames() -> list[str]:
    a = _auth()
    try:
        with a._get_connection() as conn:
            return [r[0] for r in conn.execute("SELECT username FROM users ORDER BY id")]
    except Exception:
        return []


def has_account() -> bool:
    return bool(usernames())


def create_account(username: str, password: str, confirm: str | None = None) -> tuple[bool, str]:
    name = (username or "").strip()
    if not name:
        return False, "Type the name you want to sign in with."
    if len(name) > 40:
        return False, "That name is too long."
    if confirm is not None and password != confirm:
        return False, "The two passwords are not the same. Type them again."
    problem = password_problem(password, name)
    if problem:
        return False, problem
    if not _auth().register_user(name, password):
        return False, "There is already an account with that name."
    return True, f"Account “{name}” created."


def sign_in(username: str, password: str) -> str | None:
    """The stored spelling of the name when the password is right, else None."""
    return _auth().authenticate(username, password)


def remember(username: str) -> None:
    _auth().save_session(username)
