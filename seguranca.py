"""Funções de segurança compartilhadas pelo Hub e pelos módulos (sem dependências externas)."""
import math
import re
from datetime import date

LIMITE_ANEXO = 20 * 1024 * 1024
MIN_SENHA = 6

# Os primeiros bytes de cada formato: impede enviar, por exemplo, um .html renomeado para .pdf.
_ASSINATURAS = {".pdf": (b"%PDF-",), ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",)}


def senha_valida(pw, login=""):
    """Levanta ValueError com a explicação se a senha for fraca."""
    if not isinstance(pw, str) or len(pw) < MIN_SENHA:
        raise ValueError(f"A senha precisa ter ao menos {MIN_SENHA} caracteres")
    if len(pw) > 200:
        raise ValueError("Senha muito longa")


def ler_upload(h, limite=LIMITE_ANEXO):
    """Lê o corpo de um upload com tamanho validado (nunca confia cegamente no Content-Length)."""
    try: n = int(h.headers.get("Content-Length") or 0)
    except ValueError: raise ValueError("Requisição inválida")
    if n <= 0: raise ValueError("Arquivo vazio")
    if n > limite: raise ValueError(f"Arquivo maior que {limite // (1024 * 1024)} MB")
    dados = h.rfile.read(n)
    if len(dados) != n: raise ValueError("Envio incompleto")
    return dados


def anexo_ok(ext, dados):
    """Confere se o conteúdo corresponde à extensão informada."""
    ext = ext.lower()
    if ext == ".xml":
        ini = dados[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
        return ini.startswith(b"<") and b"<!ENTITY" not in dados[:65536].upper()
    return any(dados.startswith(a) for a in _ASSINATURAS.get(ext, ()))


def cabecalhos_download(ext, nome_original, quote):
    """Tipo e disposição seguros para servir um anexo.
    PDF/PNG/JPG abrem no navegador; XML é sempre baixado (um XML aberto no navegador pode executar script)."""
    ext = ext.lower()
    nome = "UTF-8''" + quote(nome_original)
    if ext == ".xml": return "application/octet-stream", {"Content-Disposition": "attachment; filename*=" + nome}
    ct = {".pdf": "application/pdf", ".png": "image/png"}.get(ext, "image/jpeg")
    return ct, {"Content-Disposition": "inline; filename*=" + nome}


def texto(d, chave, maximo, obrigatorio=False, nome=None):
    v = d.get(chave, "")
    v = "" if v is None else str(v).strip()
    if obrigatorio and not v: raise ValueError(f"Informe {nome or chave}")
    if len(v) > maximo: raise ValueError(f"{(nome or chave).capitalize()} muito longo (máx. {maximo} caracteres)")
    return v


def numero(d, chave, nome, padrao=0.0, maximo=1e9):
    v = d.get(chave)
    if v in (None, ""): return float(padrao)
    try: x = float(str(v).replace(",", "."))
    except ValueError: raise ValueError(f"{nome} inválido")
    if not math.isfinite(x) or x < 0 or x > maximo: raise ValueError(f"{nome} inválido")
    return x


def data_iso(s, nome="Data"):
    try: return date.fromisoformat(str(s)).isoformat()
    except ValueError: raise ValueError(f"{nome} inválida")


_ORIGEM = re.compile(r"^https?://([^/]+)$", re.I)


def origem_ok(h):
    """Proteção contra CSRF (defesa extra além do cookie SameSite=Strict):
    em requisições que alteram dados, a origem precisa ser o próprio site."""
    if h.command in ("GET", "HEAD", "OPTIONS"): return True
    sfs = h.headers.get("Sec-Fetch-Site")
    if sfs and sfs not in ("same-origin", "none"): return False
    org = h.headers.get("Origin")
    if org is None: return True
    m = _ORIGEM.match(org.strip())
    return bool(m) and m.group(1).lower() == (h.headers.get("Host") or "").lower()
