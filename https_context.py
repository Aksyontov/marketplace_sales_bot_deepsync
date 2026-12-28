import ssl
import sys
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def https_context() -> ssl.SSLContext | None:
    if sys.platform != "darwin":
        return None

    paths = ssl.get_default_verify_paths()
    macos_bundle = Path("/etc/ssl/cert.pem")
    # The python.org installer can leave OpenSSL without a certificate bundle.
    if paths.cafile or paths.capath or not macos_bundle.is_file():
        return None

    context = ssl.create_default_context(cafile=str(macos_bundle))
    context.set_alpn_protocols(["http/1.1"])
    return context
