"""Inline controls shared by QR login and camera status notices."""

START_LOGIN = "v380:login"
RENEW_LOGIN = "v380:renew"


def login_keyboard(renew=False):
    return {"inline_keyboard": [[{
        "text": "Renew V380 sign-in" if renew else "Sign in to V380",
        "callback_data": RENEW_LOGIN if renew else START_LOGIN,
    }]]}
