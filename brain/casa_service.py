"""
casa_service.py — Casa inteligente do Tupã pelo Home Assistant (estado real e comandos).

A lista de aparelhos fica em casa_dispositivos.json (criada na primeira execução; pode ser editada):
    chave, nome, icone, entidade (entity_id do Home Assistant), tipo (luz, dimmer, tv, aspirador, tomada),
    apelidos (nomes aceitos por voz), oculto (não aparece no HUD), critico (não desliga durante impressão).

Configuração no brain/.env:
    HASS_URL=http://127.0.0.1:8123
    HASS_TOKEN=token_de_longa_duracao
"""

import json
import os
import re
import threading
import time
import unicodedata

import requests
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_DISPOSITIVOS = os.path.join(BASE_DIR, "casa_dispositivos.json")
load_dotenv(os.path.join(BASE_DIR, ".env"))

DISPOSITIVOS_PADRAO = [
    {"chave": "luz_quarto", "nome": "Luz do quarto", "icone": "🌙", "tipo": "dimmer",
     "entidade": "light.dimmer_quarto_sonoff_1000d7a29c", "apelidos": ["luz do quarto", "dimmer", "dimmer do quarto"]},
    {"chave": "luz_estudo", "nome": "Luz de estudo", "icone": "💡", "tipo": "luz",
     "entidade": "switch.interruptor_do_quarto_sonoff_1000f401cd_1", "apelidos": ["luz de estudo", "estudo", "luminaria"]},
    {"chave": "luz_principal", "nome": "Luz principal", "icone": "🔆", "tipo": "luz",
     "entidade": "switch.interruptor_do_quarto_sonoff_1000f401cd_2", "apelidos": ["luz principal", "luz do teto"]},
    {"chave": "luz_externa", "nome": "Luz externa", "icone": "🏮", "tipo": "luz",
     "entidade": "switch.interruptor_do_quarto_sonoff_1000f401cd_3", "apelidos": ["luz externa", "luz de fora"]},
    {"chave": "tv_lg", "nome": "TV LG", "icone": "📺", "tipo": "tv",
     "entidade": "media_player.quarto_thor_lg_webos_tv_lr600bpsa", "apelidos": ["tv lg", "televisao lg", "lg"]},
    {"chave": "tv_thor", "nome": "TV Thor", "icone": "🖥️", "tipo": "tv",
     "entidade": "media_player.tv_thor", "apelidos": ["tv thor", "tcl thor", "televisao thor"]},
    {"chave": "tv_quarto_tcl", "nome": "TV do quarto", "icone": "📡", "tipo": "tv",
     "entidade": "media_player.tv_do_quarto", "apelidos": ["tv do quarto", "tcl do quarto", "tv tcl"]},
    {"chave": "aspirador", "nome": "Doidinha", "icone": "🧹", "tipo": "aspirador",
     "entidade": "vacuum.doidinha", "apelidos": ["doidinha", "aspirador", "robo aspirador"]},
    {"chave": "tomada_impressora", "nome": "Tomada da impressora 3D", "icone": "🖨️", "tipo": "tomada",
     "entidade": "switch.impressora_3d_socket_1", "apelidos": ["tomada da impressora", "impressora 3d", "impressora"],
     "oculto": True, "critico": True},
]

ESTADOS_ASPIRADOR = {
    "cleaning": "LIMPANDO", "docked": "NA BASE", "returning": "VOLTANDO À BASE",
    "idle": "PARADA", "paused": "PAUSADA", "error": "ERRO",
}
TIPOS_LUZ = ("luz", "dimmer")


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", str(texto or "").lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[_\-]+", " ", texto)).strip()


ACOES = {
    "ligar": "ligar", "liga": "ligar", "acender": "ligar", "acende": "ligar", "on": "ligar", "iniciar": "ligar",
    "desligar": "desligar", "desliga": "desligar", "apagar": "desligar", "apaga": "desligar", "off": "desligar",
    "alternar": "alternar", "toggle": "alternar", "inverter": "alternar",
    "brilho": "brilho", "dimmer": "brilho", "intensidade": "brilho",
}


class CasaService:
    def __init__(self):
        self.url = os.getenv("HASS_URL", "").strip().rstrip("/")
        self.token = os.getenv("HASS_TOKEN", "").strip()
        self.session = requests.Session()
        self._lock = threading.Lock()
        self._cache = (0.0, None)
        self.dispositivos = self._carregar()

    # ------------------------------------------------------------------ configuração
    def _carregar(self) -> list:
        if not os.path.exists(ARQUIVO_DISPOSITIVOS):
            try:
                with open(ARQUIVO_DISPOSITIVOS, "w", encoding="utf-8") as f:
                    json.dump(DISPOSITIVOS_PADRAO, f, ensure_ascii=False, indent=2)
            except OSError as e:
                print(f"⚠️ [CASA] Não consegui criar {ARQUIVO_DISPOSITIVOS}: {e}")
            return [dict(d) for d in DISPOSITIVOS_PADRAO]
        try:
            with open(ARQUIVO_DISPOSITIVOS, encoding="utf-8") as f:
                dados = json.load(f)
            lista = [d for d in dados if isinstance(d, dict) and d.get("chave") and d.get("entidade")]
            return lista or [dict(d) for d in DISPOSITIVOS_PADRAO]
        except Exception as e:
            print(f"⚠️ [CASA] casa_dispositivos.json inválido ({e}); usando a lista padrão.")
            return [dict(d) for d in DISPOSITIVOS_PADRAO]

    def ativo(self) -> bool:
        return bool(self.url and self.token and self.dispositivos)

    def por_chave(self, chave: str):
        return next((d for d in self.dispositivos if d["chave"] == chave), None)

    # ------------------------------------------------------------------ Home Assistant
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    def _estados_ha(self, max_age: float = 2.0) -> dict:
        instante, estados = self._cache
        if estados is not None and time.time() - instante < max_age:
            return estados
        with self._lock:
            instante, estados = self._cache
            if estados is not None and time.time() - instante < max_age:
                return estados
            r = self.session.get(f"{self.url}/api/states", headers=self._headers(), timeout=5)
            r.raise_for_status()
            estados = {s["entity_id"]: s for s in r.json()}
            self._cache = (time.time(), estados)
            return estados

    def _servico(self, dominio: str, servico: str, dados: dict):
        r = self.session.post(f"{self.url}/api/services/{dominio}/{servico}", headers=self._headers(), json=dados, timeout=8)
        r.raise_for_status()
        self._cache = (0.0, None)

    # ------------------------------------------------------------------ estado
    @staticmethod
    def _resumo(disp: dict, st) -> dict:
        tipo = disp.get("tipo", "luz")
        base = {"chave": disp["chave"], "nome": disp["nome"], "icone": disp.get("icone", ""), "tipo": tipo,
                "oculto": bool(disp.get("oculto")), "ligado": None, "disponivel": False, "rotulo": "NÃO ENCONTRADO"}
        if st is None:
            return base
        s = st.get("state")
        atributos = st.get("attributes", {}) or {}
        if s in ("unavailable", "unknown", None):
            base["rotulo"] = "INDISPONÍVEL"
            return base
        base["disponivel"] = True
        if tipo == "aspirador":
            base["ligado"] = s in ("cleaning", "returning")
            base["rotulo"] = ESTADOS_ASPIRADOR.get(s, str(s).upper())
            if atributos.get("battery_level") is not None:
                base["bateria"] = atributos["battery_level"]
        elif tipo == "tv":
            base["ligado"] = s not in ("off", "standby")
            base["rotulo"] = "LIGADA" if base["ligado"] else "DESLIGADA"
            if base["ligado"] and atributos.get("source"):
                base["rotulo"] += " · " + str(atributos["source"])[:18]
        else:
            base["ligado"] = s == "on"
            base["rotulo"] = "LIGADO" if base["ligado"] else "DESLIGADO"
            if tipo == "dimmer" and base["ligado"] and atributos.get("brightness") is not None:
                base["brilho"] = max(1, round(float(atributos["brightness"]) * 100 / 255))
        return base

    def estado(self, incluir_ocultos: bool = False) -> dict:
        lista = [d for d in self.dispositivos if incluir_ocultos or not d.get("oculto")]
        if not self.ativo():
            return {"ok": False, "erro": "Home Assistant não configurado (HASS_URL e HASS_TOKEN).",
                    "dispositivos": [self._resumo(d, None) | {"rotulo": "SEM CONFIGURAÇÃO"} for d in lista]}
        try:
            estados = self._estados_ha()
        except Exception as e:
            return {"ok": False, "erro": f"Home Assistant sem resposta ({type(e).__name__}).",
                    "dispositivos": [self._resumo(d, None) | {"rotulo": "SEM RESPOSTA"} for d in lista]}
        return {"ok": True, "dispositivos": [self._resumo(d, estados.get(d["entidade"])) for d in lista]}

    # ------------------------------------------------------------------ comandos
    def comandar(self, chave: str, acao: str, valor: str = "") -> tuple:
        disp = self.por_chave(chave)
        if not disp:
            return False, "Aparelho desconhecido."
        if not self.ativo():
            return False, "Home Assistant não configurado."
        nome, entidade, tipo = disp["nome"], disp["entidade"], disp.get("tipo", "luz")
        dominio = entidade.split(".", 1)[0]
        acao = ACOES.get(normalizar(acao), normalizar(acao))
        try:
            st = self._estados_ha(max_age=0.5).get(entidade)
        except Exception as e:
            return False, f"Não consegui falar com o Home Assistant ({type(e).__name__})."
        s = st.get("state") if st else None
        if s in (None, "unavailable", "unknown") and acao != "ligar":
            return False, f"{nome} está indisponível no momento."

        if acao == "alternar":
            if tipo == "aspirador":
                acao = "desligar" if s == "cleaning" else "ligar"
            elif tipo == "tv":
                acao = "desligar" if s not in ("off", "standby", None, "unavailable", "unknown") else "ligar"
            else:
                acao = "desligar" if s == "on" else "ligar"

        if acao == "desligar" and disp.get("critico"):
            try:
                from octoprint_service import octoprint_service
                imprimindo = octoprint_service.esta_imprimindo()
            except Exception:
                imprimindo = True
            if imprimindo:
                return False, f"{nome}: desligamento bloqueado, há uma impressão em andamento."

        try:
            if tipo == "aspirador":
                if acao not in ("ligar", "desligar"):
                    return False, f"Ação '{acao}' não serve para o aspirador."
                self._servico("vacuum", "start" if acao == "ligar" else "return_to_base", {"entity_id": entidade})
                return True, f"{nome}: " + ("iniciando a limpeza." if acao == "ligar" else "voltando para a base.")
            if acao == "brilho":
                if dominio != "light":
                    return False, f"{nome} não tem ajuste de brilho."
                try:
                    pct = max(0, min(100, int(float(str(valor).replace("%", "").strip()))))
                except ValueError:
                    return False, "Brilho inválido."
                if pct == 0:
                    self._servico("light", "turn_off", {"entity_id": entidade})
                    return True, f"Desligando {nome}."
                self._servico("light", "turn_on", {"entity_id": entidade, "brightness_pct": pct})
                return True, f"{nome} em {pct}%."
            if acao in ("ligar", "desligar"):
                self._servico(dominio, "turn_on" if acao == "ligar" else "turn_off", {"entity_id": entidade})
                return True, ("Ligando " if acao == "ligar" else "Desligando ") + nome + "."
            return False, f"Ação '{acao}' não suportada para {nome}."
        except requests.HTTPError as e:
            codigo = e.response.status_code if e.response is not None else "?"
            return False, f"O Home Assistant recusou o comando para {nome} (HTTP {codigo})."
        except Exception as e:
            return False, f"Não consegui falar com o Home Assistant ({type(e).__name__})."

    # ------------------------------------------------------------------ voz (iot_service)
    def encontrar(self, termo: str) -> list:
        t = normalizar(termo)
        if not t:
            return []
        if t in ("luz", "a luz", "lampada", "a lampada", "a luz do quarto principal"):
            principal = self.por_chave("luz_principal")
            return [principal] if principal else []
        if re.search(r"\b(tudo|todas as luzes|todas luzes|luzes)\b", t):
            return [d for d in self.dispositivos if d.get("tipo") in TIPOS_LUZ]
        if re.search(r"\b(todas as tvs|todas as televisoes|televisoes|tvs)\b", t):
            return [d for d in self.dispositivos if d.get("tipo") == "tv"]
        melhores, melhor = [], 0
        for d in self.dispositivos:
            pontos = 0
            for nome in [d["nome"], d["chave"]] + list(d.get("apelidos", [])):
                n = normalizar(nome)
                if not n:
                    continue
                if n == t:
                    pontos = max(pontos, 1000)
                elif re.search(r"\b" + re.escape(n) + r"\b", t):
                    pontos = max(pontos, len(n))
                elif len(t) >= 4 and t in n:
                    pontos = max(pontos, len(t))
            if pontos > melhor:
                melhores, melhor = [d], pontos
            elif pontos and pontos == melhor:
                melhores.append(d)
        return melhores

    def nomes_disponiveis(self) -> str:
        return ", ".join(d["nome"] for d in self.dispositivos if not d.get("oculto"))

    def controlar_texto(self, dispositivo: str, acao: str, valor: str = ""):
        """Comando por voz. Devolve None se nenhum aparelho do Home Assistant corresponder ao nome."""
        alvos = self.encontrar(dispositivo)
        if not alvos:
            return None
        return " ".join(self.comandar(d["chave"], acao, valor)[1] for d in alvos)

    def listar_texto(self, dispositivo: str = ""):
        termo = normalizar(dispositivo)
        alvos = None
        if termo and termo not in ("tudo", "todos", "casa", "dispositivos", "aparelhos"):
            alvos = {d["chave"] for d in self.encontrar(dispositivo)}
            if not alvos:
                return None
        est = self.estado(incluir_ocultos=True)
        if not est["ok"]:
            return est["erro"]
        partes = [f"{d['nome']}: {d['rotulo'].lower()}" + (f" a {d['brilho']}%" if d.get("brilho") else "")
                  for d in est["dispositivos"] if alvos is None or d["chave"] in alvos]
        return "; ".join(partes) + "." if partes else None


casa_service = CasaService()


if __name__ == "__main__":
    print(json.dumps(casa_service.estado(incluir_ocultos=True), ensure_ascii=False, indent=2))
