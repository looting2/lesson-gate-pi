"""Nintendo Switch Parental Controls: moving some of his reward time to his Switch as extra play time.

Nintendo has no official API for this. It uses pynintendoparental, the unofficial library behind Home
Assistant's Nintendo integration, which talks to Nintendo's servers the way the Parental Controls phone app
does. It can stop working if Nintendo changes their servers, until the library is updated (update.sh
updates it). Plain functions with no web or database code; each call makes its own short connection.

The login token (session token) is the parent's Nintendo Account login: it is kept on the Pi and only sent to
Nintendo.
"""
import asyncio

LANGUAGE = "en-US"


class SwitchError(Exception):
    """Something Nintendo (or the library) refused; the message is for the parent."""


def _library():
    try:
        import aiohttp  # noqa: F401  (installed with the library)
        from pynintendoparental import NintendoParental
        from pynintendoparental.authenticator import Authenticator
    except ImportError as error:
        raise SwitchError("The Nintendo library is not installed yet. Run ./update.sh on the Pi.") from error
    return NintendoParental, Authenticator


def start_login() -> tuple:
    """(Nintendo sign-in address to open, the secret that finishes it). The secret is needed in finish_login."""
    _, Authenticator = _library()

    async def run():
        import aiohttp
        async with aiohttp.ClientSession() as session:
            auth = Authenticator(client_session=session)
            return auth.login_url, auth._auth_code_verifier  # kept between the two steps of the dashboard

    return asyncio.run(run())


def finish_login(verifier: str, pasted_link: str) -> str:
    """The session token from the "Select this person" link the parent copied. Raises SwitchError."""
    _, Authenticator = _library()

    async def run():
        import aiohttp
        async with aiohttp.ClientSession() as session:
            auth = Authenticator(client_session=session)
            auth._auth_code_verifier = verifier
            await auth.async_complete_login(pasted_link)
            return auth.session_token

    try:
        token = asyncio.run(run())
    except SwitchError:
        raise
    except Exception as error:  # noqa: BLE001 - the library raises many kinds; the parent gets the reason
        raise SwitchError(f"Nintendo did not accept that link ({error}). Start again and paste the new link.") from error
    if not token:
        raise SwitchError("Nintendo did not return a login. Start again.")
    return token


async def _connect(session, token: str, timezone: str):
    NintendoParental, Authenticator = _library()
    auth = Authenticator(session_token=token, client_session=session)
    await auth.async_complete_login(use_session_token=True)
    nintendo = NintendoParental(auth, timezone, LANGUAGE)
    await nintendo.update(monthly_summary=False)
    return nintendo


def _describe(device) -> dict:
    limit = device.limit_time
    return {"id": device.device_id, "name": device.name or "Nintendo Switch", "model": device.model,
            "played": int(device.today_playing_time or 0),
            "limit": None if limit is None else int(limit),
            "extra": int(device.extra_playing_time or 0),
            "suspends": bool(device.forced_termination_mode)}


def devices(token: str, timezone: str) -> list:
    """The account's consoles with today's play time and limit. Raises SwitchError."""
    _library()  # a clear message when the library isn't installed
    async def run():
        import aiohttp
        async with aiohttp.ClientSession() as session:
            nintendo = await _connect(session, token, timezone)
            return [_describe(d) for d in nintendo.devices.values()]

    try:
        return asyncio.run(run())
    except SwitchError:
        raise
    except Exception as error:  # noqa: BLE001
        raise SwitchError(f"Couldn't reach Nintendo ({error}).") from error


def grant(token: str, timezone: str, device_id: str, minutes: int) -> dict:
    """Add extra play time for today on one console (Nintendo's "extend play time"), on top of its own daily
    allotment, which is left as it is. Returns the console's state afterwards. Raises SwitchError."""
    _library()

    async def run():
        import aiohttp
        async with aiohttp.ClientSession() as session:
            nintendo = await _connect(session, token, timezone)
            device = nintendo.devices.get(device_id)
            if device is None:
                raise SwitchError("That Switch is no longer on the Nintendo account. Choose it again.")
            await device.add_extra_time(int(minutes))
            return _describe(device)

    try:
        return asyncio.run(run())
    except SwitchError:
        raise
    except Exception as error:  # noqa: BLE001
        raise SwitchError(f"Couldn't add time to the Switch ({error}).") from error
