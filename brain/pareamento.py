"""
pareamento.py — Códigos de pareamento do HUD: valem 30 minutos e uma única vez.

O código só é guardado como hash em pareamento.json (permissão 600). Assim o servidor do HUD
e o comando /parear do Telegram usam o mesmo cadastro.

Uso no terminal:  ../.venv/bin/python pareamento.py --telegram   (gera e manda ao Telegram do dono)
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARQUIVO = os.path.join(BASE_DIR, "pareamento.json")
ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"     # sem 0/O, 1/I/L
VALIDADE_MIN = 30
_lock = threading.Lock()


def _normalizar(codigo: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())


def _hash(codigo: str) -> str:
    return hashlib.sha256(_normalizar(codigo).encode()).hexdigest()


def _ler() -> dict:
    try:
        with open(ARQUIVO, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"codigos": []}


def _gravar(dados: dict):
    temporario = ARQUIVO + ".tmp"
    descritor = os.open(temporario, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descritor, "w", encoding="utf-8") as f:
        json.dump(dados, f)
    os.chmod(temporario, 0o600)
    os.replace(temporario, ARQUIVO)


def gerar(validade_min: int = VALIDADE_MIN) -> str:
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(8))
    with _lock:
        dados = _ler()
        agora = time.time()
        validos = [c for c in dados.get("codigos", []) if c.get("expira", 0) > agora and not c.get("usado")]
        validos = validos[-4:] + [{"hash": _hash(codigo), "expira": agora + validade_min * 60}]
        _gravar({"codigos": validos})
    return codigo


def consumir(codigo: str) -> bool:
    if not codigo or len(_normalizar(codigo)) != 8:
        return False
    alvo = _hash(codigo)
    with _lock:
        dados = _ler()
        agora = time.time()
        aceito = False
        for item in dados.get("codigos", []):
            if not item.get("usado") and item.get("expira", 0) > agora and hmac.compare_digest(item.get("hash", ""), alvo):
                item["usado"] = agora
                aceito = True
        if aceito:
            _gravar(dados)
    return aceito


def formatar(codigo: str) -> str:
    codigo = _normalizar(codigo)
    return codigo[:4] + "-" + codigo[4:]


def links(codigo: str) -> list:
    porta = os.getenv("DOCK_HTTPS_PORT", "8443")
    hosts = [h.strip() for h in os.getenv("DOCK_PAREAMENTO_HOSTS", "192.168.15.199,100.120.152.123").split(",") if h.strip()]
    return [f"https://{host}:{porta}/parear?codigo={_normalizar(codigo)}" for host in hosts]


def mensagem(codigo: str) -> str:
    return "\n".join([
        f"🔐 Código de pareamento do HUD (vale {VALIDADE_MIN} minutos e uma única vez):",
        "",
        formatar(codigo),
        "",
        "No app do HUD (tela de início do iPhone): digite o código na tela de pareamento.",
        "No Safari: abra um dos links abaixo.",
    ] + links(codigo))


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    novo = gerar()
    if "--telegram" in sys.argv:
        import requests
        resposta = requests.post(
            f"https://api.telegram.org/bot{os.getenv('TELEGRAM_BOT_TOKEN', '')}/sendMessage",
            json={"chat_id": os.getenv("TELEGRAM_CHAT_ID", ""), "text": mensagem(novo)},
            timeout=15,
        )
        print("Código enviado ao Telegram." if resposta.ok else f"Falha no Telegram: HTTP {resposta.status_code}")
    else:
        print(mensagem(novo))
