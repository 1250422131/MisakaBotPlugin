from urllib.parse import urlsplit


def cdn_image_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname and parsed.hostname.endswith(".hdslb.com")
            and parsed.username is None and parsed.port in {None, 443}
            and parsed.path
        ):
            return parsed._replace(scheme="https").geturl()
    except ValueError:
        return None
    return None
