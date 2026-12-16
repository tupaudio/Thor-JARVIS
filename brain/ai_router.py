"""
ai_router.py — Roteamento de IA do J.A.R.V.I.S. (nuvem × Ollama local).

Mudanças principais em relação à versão anterior:
  * O "modo local" deixou de pedir a um LLM de 3B para improvisar respostas sobre o sistema
    (era uma das fontes das alucinações com "C:\\"). Pedidos de sistema/hardware/IoT/braço são
    reconhecidos por INTENÇÃO (regex com limite de palavra, sem acento) e executados por código.
    O Ollama só conversa livremente quando o modo é `local_only`.
  * Status do Ollama com cache de 5 s (antes cada comando do usuário fazia um GET bloqueante).
  * Histórico de OpenAI/Claude limitado e sempre iniciando com 'user' (a API da Anthropic exige).
  * Modelos de nuvem configuráveis por .env; escrita do .env atômica (env_utils).
"""

import os
import re
import time
import unicodedata
import threading
from collections import deque

import requests
from dotenv import load_dotenv

from env_utils import atualizar_env, ENV_PATH

load_dotenv(ENV_PATH)

# Pedidos que SEMPRE vão para a nuvem (precisam de ferramentas/rede), mesmo que contenham uma palavra "local".
_RE_NUVEM = re.compile(
    r"\b(pesquis\w*|busc\w*|noticia\w*|youtube|resum\w*|e-?mail\w*|spotify|to(ca|car|que)|musica\w*|"
    r"agenda\w*|compromiss\w*|clima|previsao|tempo|chuva|graus|rota|transito|waze|notion|whatsapp|telegram|"
    r"jogo\w*|partida\w*|campeonato|futebol|escalac\w+|gasto\w*|protocolo\w*|sentinela|persona\w*|personalidade|"
    r"impressora|foto|camera)\b"
)

# (intenção, regex) — a primeira que casar vence. Texto já normalizado (minúsculo, sem acento).
_INTENCOES = [
    ("ollama",        re.compile(r"\bollama\b")),
    ("armazenamento", re.compile(r"\b(hd|ssd|nvme|disco|armazenamento|storage)\b")),
    ("hardware",      re.compile(r"\b(hardware|especificac\w+|optiplex|que maquina|modelo d[aeo] (maquina|cpu|processador)|qual (e )?o? ?processador|que processador)\b")),
    ("status",        re.compile(r"\b(status|estado|telemetria|como (esta|anda|vai))\b.*\b(servidor|sistema|computador|pc|maquina)\b"
                                 r"|\b(servidor|sistema|computador|pc)\b.*\b(status|estado|telemetria)\b"
                                 r"|\b(uso de (cpu|memoria|ram)|temperatura (d[ao]|n[ao]) (servidor|cpu|pc|processador|maquina)|cpu|memoria|ram)\b")),
    ("luz",           re.compile(r"\b(luz|luzes|lampada\w*|fita led|led|tomada\w*|dimmer)\b")),
    ("braco",         re.compile(r"\b(acen\w+|apont\w+|braco|repouso|joinha|positivo|tchau)\b")),
    ("hora",          re.compile(r"\b(que horas( sao)?|hora atual|qual a hora|que horas sao)\b")),
    ("data",          re.compile(r"\b(que dia e hoje|data de hoje|qual a data|em que dia estamos)\b")),
]


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto.lower().strip())
    return "".join(c for c in t if not unicodedata.combining(c))


class AIRouter:
    def __init__(self):
        self._lock = threading.Lock()
        self._hist_lock = threading.Lock()
        self._http = requests.Session()
        self._cache_ollama = (0.0, None)
        self.historico = deque(maxlen=12)  # mensagens user/assistant alternadas, limitadas
        self.carregar_configuracoes()

    # ---------------------------------------------------------------- config
    def carregar_configuracoes(self):
        self.ai_mode = os.getenv("AI_MODE", "hybrid").lower().strip()
        self.cloud_provider = os.getenv("CLOUD_AI_PROVIDER", "gemini").lower().strip()
        self.local_model = os.getenv("LOCAL_AI_MODEL", "bonsai-2:9b").strip()
        self.local_model_heavy = os.getenv("LOCAL_AI_MODEL_HEAVY", "bonsai-2:27b").strip()
        self.ollama_url = os.getenv("LOCAL_OLLAMA_URL", "http://127.0.0.1:11435").strip().rstrip("/")
        # llama.cpp (llama-server, API OpenAI): um servidor para respostas rápidas e outro para tarefas complexas
        self.local_backend = os.getenv("LOCAL_AI_BACKEND", "ollama").lower().strip()
        self.local_url_rapido = os.getenv("LOCAL_AI_URL", "").strip().rstrip("/") or self.ollama_url
        self.local_url_pesado = os.getenv("LOCAL_AI_URL_HEAVY", "").strip().rstrip("/") or self.local_url_rapido
        self.openai_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
        self.anthropic_model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5").strip()

    def definir_modo(self, modo: str) -> str:
        modo = normalizar(modo)
        if modo in ("hybrid", "hibrido"):
            self.ai_mode = "hybrid"
            msg = "Modo híbrido: comandos de sistema, luzes e braço rodam localmente; o resto vai para a nuvem."
        elif modo in ("local", "local_only", "offline"):
            self.ai_mode = "local_only"
            msg = f"Modo local/offline ({self.local_model} via Ollama)."
        elif modo in ("cloud", "cloud_only", "online", "nuvem"):
            self.ai_mode = "cloud_only"
            msg = f"Modo nuvem exclusiva ({self.cloud_provider.upper()})."
        else:
            return f"Modo '{modo}' não reconhecido. Opções: hybrid, cloud_only, local_only."
        atualizar_env("AI_MODE", self.ai_mode)
        return msg

    def definir_provedor_nuvem(self, provedor: str) -> str:
        p = normalizar(provedor)
        if "gemini" in p or "google" in p:
            self.cloud_provider, nome = "gemini", "Google Gemini"
        elif "openai" in p or "chatgpt" in p or "gpt" in p:
            self.cloud_provider, nome = "openai", "OpenAI"
        elif "claude" in p or "anthropic" in p:
            self.cloud_provider, nome = "claude", "Anthropic Claude"
        else:
            return f"Provedor '{provedor}' não suportado. Opções: gemini, openai, claude."
        atualizar_env("CLOUD_AI_PROVIDER", self.cloud_provider)
        with self._hist_lock:
            self.historico.clear()
        return f"Motor de nuvem alterado para {nome}."

    def definir_modelo_local(self, modelo: str) -> str:
        self.local_model = modelo.strip()
        atualizar_env("LOCAL_AI_MODEL", self.local_model)
        return f"Modelo local do Ollama definido para {self.local_model}."

    # ------------------------------------------------------------- intenções
    def detectar_intencao_local(self, texto: str):
        """Retorna 'status', 'hardware', 'armazenamento', 'ollama', 'luz', 'braco', 'hora', 'data' ou None."""
        t = normalizar(texto)
        if len(t) > 140 or _RE_NUVEM.search(t):
            return None
        for nome, rx in _INTENCOES:
            if rx.search(t):
                return nome
        return None

    def is_tarefa_local(self, texto: str) -> bool:  # compatibilidade
        return self.detectar_intencao_local(texto) is not None

    # ---------------------------------------------------------------- Ollama
    def status_ollama(self, force: bool = False) -> dict:
        """Estado do Ollama com cache (5 s online / 3 s offline). Nunca levanta exceção."""
        agora = time.monotonic()
        with self._lock:
            ts, dado = self._cache_ollama
            if not force and dado is not None and agora - ts < (5.0 if dado["online"] else 3.0):
                return dado
        if self.local_backend == "llamacpp":
            dado = self._status_llamacpp()
            with self._lock:
                self._cache_ollama = (agora, dado)
            return dado
        try:
            r = self._http.get(f"{self.ollama_url}/api/tags", timeout=(0.5, 1.5))
            r.raise_for_status()
            modelos = [m["name"] for m in r.json().get("models", []) if m.get("name")]
            carregados = []
            try:
                p = self._http.get(f"{self.ollama_url}/api/ps", timeout=(0.5, 1.0))
                carregados = [m["name"] for m in p.json().get("models", []) if m.get("name")]
            except Exception:
                pass
            resumo = (f"online, {len(modelos)} modelo(s) baixado(s): {', '.join(modelos) or 'nenhum'}"
                      + (f"; em memória agora: {', '.join(carregados)}" if carregados else ""))
            dado = {"online": True, "url": self.ollama_url, "modelos": modelos, "carregados": carregados, "resumo": resumo, "msg": resumo}
        except Exception:
            dado = {"online": False, "url": self.ollama_url, "modelos": [], "carregados": [],
                    "resumo": f"offline (sem resposta em {self.ollama_url}; verifique 'systemctl status ollama')"}
            dado["msg"] = dado["resumo"]
        with self._lock:
            self._cache_ollama = (agora, dado)
        return dado

    # ---------------------------------------------------------------- llama.cpp (llama-server)
    _RE_COMPLEXO = re.compile(r"\b(explique|explica|por que|porque|analis\w+|compar\w+|planej\w+|calcul\w+|resum\w+"
                              r"|diferenca|como funciona|passo a passo|projet\w+|estrategi\w+)\b")

    def _parece_complexo(self, texto: str) -> bool:
        t = normalizar(texto)
        return len(t) > 180 or bool(self._RE_COMPLEXO.search(t))

    def _status_llamacpp(self) -> dict:
        partes, modelos, online, vistos = [], [], False, set()
        for papel, url in (("rápido", self.local_url_rapido), ("complexo", self.local_url_pesado)):
            if url in vistos:
                continue
            vistos.add(url)
            try:
                pronto = self._http.get(f"{url}/health", timeout=(0.5, 1.5)).status_code == 200
                lista = self._http.get(f"{url}/v1/models", timeout=(0.5, 2.0)).json().get("data") or [{}]
                apelido = lista[0].get("id") or url
            except Exception:
                partes.append(f"{papel}: sem resposta em {url}")
                continue
            modelos.append(apelido)
            partes.append(f"{papel}: {apelido}" + ("" if pronto else " (carregando)"))
            online = online or pronto
        resumo = ("online, " if online else "offline, ") + "; ".join(partes)
        return {"online": online, "url": self.local_url_rapido, "modelos": modelos,
                "carregados": modelos if online else [], "resumo": resumo, "msg": resumo}

    def _executar_llamacpp(self, prompt: str, sistema: str, pesado=None) -> dict:
        """Pergunta simples vai ao servidor rápido; complexa vai ao pesado, com o rápido como reserva."""
        usar_pesado = self._parece_complexo(prompt) if pesado is None else bool(pesado)
        tentativas = [(self.local_url_rapido, 220, 40)]
        if usar_pesado and self.local_url_pesado != self.local_url_rapido:
            tentativas.insert(0, (self.local_url_pesado, 420, 120))
        erro = ""
        for url, max_tokens, prazo in tentativas:
            corpo = {"messages": [{"role": "system", "content": sistema}, {"role": "user", "content": prompt}],
                     "max_tokens": max_tokens, "temperature": 0.3, "stream": False}
            try:
                t0 = time.monotonic()
                r = self._http.post(f"{url}/v1/chat/completions", json=corpo, timeout=(1.0, prazo))
                r.raise_for_status()
                dados = r.json()
                texto = (dados["choices"][0]["message"].get("content") or "").strip()
                texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()
                if texto:
                    return {"sucesso": True, "resposta": texto, "modelo": dados.get("model") or url,
                            "tempo": time.monotonic() - t0, "pesado": url == self.local_url_pesado}
                erro = "resposta vazia"
            except Exception as e:
                erro = str(e)
        return {"sucesso": False, "erro": erro}

    def testar_ollama_online(self) -> bool:
        return self.status_ollama()["online"]

    def executar_local(self, prompt: str, system_prompt: str = "", pesado=None) -> dict:
        """Conversa livre no Ollama (usado só no modo local_only)."""
        if not self.testar_ollama_online():
            return {"sucesso": False, "erro": f"Ollama offline em {self.ollama_url}."}
        sistema = (
            f"Você é {self._nome_persona()}, assistente de bancada rodando em um servidor Debian GNU/Linux. "
            "Responda em português, de forma curta e objetiva. "
            "NUNCA invente informações sobre arquivos, discos, hardware ou o estado do sistema, e nunca "
            "mencione Windows ou unidades como C:. Se não souber, diga que precisa consultar o servidor."
        )
        if system_prompt:
            sistema += f"\n{system_prompt}"
        if self.local_backend == "llamacpp":
            return self._executar_llamacpp(prompt, sistema, pesado=pesado)
        payload = {
            "model": self.local_model, "prompt": prompt, "system": sistema, "stream": False,
            "keep_alive": os.getenv("OLLAMA_KEEP_ALIVE", "30m"),  # mantém o modelo na RAM: corta a latência de partida a frio
            "options": {"temperature": 0.3, "num_predict": 160},
        }
        try:
            t0 = time.monotonic()
            r = self._http.post(f"{self.ollama_url}/api/generate", json=payload, timeout=(1.0, 25))
            if r.status_code == 200:
                texto = r.json().get("response", "").strip()
                return {"sucesso": True, "resposta": texto, "modelo": self.local_model, "tempo": time.monotonic() - t0}
            return {"sucesso": False, "erro": f"Ollama HTTP {r.status_code}"}
        except Exception as e:
            return {"sucesso": False, "erro": str(e)}

    @staticmethod
    def _nome_persona() -> str:
        try:
            from persona_manager import persona_manager
            return persona_manager.obter_persona().get("nome", "Tupã")
        except Exception:
            return "Tupã"

    # ------------------------------------------------------ nuvem via REST
    def _montar_mensagens(self, prompt: str) -> list:
        with self._hist_lock:
            msgs = list(self.historico)
        while msgs and msgs[0]["role"] != "user":
            msgs.pop(0)
        msgs.append({"role": "user", "content": prompt})
        return msgs

    def _registrar(self, prompt: str, resposta: str):
        with self._hist_lock:
            self.historico.append({"role": "user", "content": prompt})
            self.historico.append({"role": "assistant", "content": resposta})

    def _obter_ferramentas_openai(self) -> tuple:
        """Gera especificações JSON Schema das JARVIS_TOOLS para Function Calling na OpenAI."""
        try:
            from jarvis_tools import JARVIS_TOOLS
            import inspect
            tools_spec = []
            mapa = {}
            for fn in JARVIS_TOOLS:
                name = fn.__name__
                mapa[name] = fn
                doc = (fn.__doc__ or "").strip()
                desc = doc.split("\n\n")[0].strip() if doc else name
                sig = inspect.signature(fn)
                props = {}
                required = []
                for p_name, p in sig.parameters.items():
                    props[p_name] = {"type": "string", "description": f"Parâmetro {p_name}"}
                    if p.default == inspect.Parameter.empty:
                        required.append(p_name)
                tools_spec.append({
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": desc[:300],
                        "parameters": {
                            "type": "object",
                            "properties": props,
                            "required": required
                        }
                    }
                })
            return tools_spec, mapa
        except Exception:
            return [], {}

    def _obter_ferramentas_claude(self) -> tuple:
        """Gera especificações JSON Schema das JARVIS_TOOLS para Tool Use na Anthropic Claude."""
        try:
            from jarvis_tools import JARVIS_TOOLS
            import inspect
            tools_spec = []
            mapa = {}
            for fn in JARVIS_TOOLS:
                name = fn.__name__
                mapa[name] = fn
                doc = (fn.__doc__ or "").strip()
                desc = doc.split("\n\n")[0].strip() if doc else name
                sig = inspect.signature(fn)
                props = {}
                required = []
                for p_name, p in sig.parameters.items():
                    props[p_name] = {"type": "string", "description": f"Parâmetro {p_name}"}
                    if p.default == inspect.Parameter.empty:
                        required.append(p_name)
                tools_spec.append({
                    "name": name,
                    "description": desc[:300],
                    "input_schema": {
                        "type": "object",
                        "properties": props,
                        "required": required
                    }
                })
            return tools_spec, mapa
        except Exception:
            return [], {}

    def executar_nuvem_openai(self, prompt: str, system_instruction: str = "") -> str:
        chave = os.getenv("OPENAI_API_KEY", "").strip()
        if not chave or "sua_chave" in chave:
            return "A chave OPENAI_API_KEY não está configurada no .env, senhor."
        msgs = ([{"role": "system", "content": system_instruction}] if system_instruction else []) + self._montar_mensagens(prompt)
        tools, mapa = self._obter_ferramentas_openai()
        payload = {
            "model": self.openai_model,
            "messages": msgs,
            "temperature": 0.7,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            r = self._http.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {chave}"},
                json=payload,
                timeout=(3, 30),
            )
            if r.status_code == 200:
                choice = r.json()["choices"][0]
                msg_resp = choice["message"]
                
                # Execução recursiva de ferramentas (Function Calling)
                if msg_resp.get("tool_calls"):
                    msgs.append(msg_resp)
                    for tc in msg_resp["tool_calls"]:
                        fn_name = tc.get("function", {}).get("name")
                        raw_args = tc.get("function", {}).get("arguments") or "{}"
                        try:
                            fn_args = json.loads(raw_args)
                        except Exception:
                            fn_args = {}
                        fn = mapa.get(fn_name)
                        try:
                            res = fn(**fn_args) if fn else f"Ferramenta {fn_name} desconhecida."
                        except Exception as e_fn:
                            res = f"Erro ao executar {fn_name}: {e_fn}"
                        msgs.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": str(res)
                        })
                    r2 = self._http.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {chave}"},
                        json={"model": self.openai_model, "messages": msgs, "temperature": 0.7},
                        timeout=(3, 30),
                    )
                    if r2.status_code == 200:
                        texto = r2.json()["choices"][0]["message"]["content"].strip()
                        self._registrar(prompt, texto)
                        return texto

                texto = (msg_resp.get("content") or "").strip()
                self._registrar(prompt, texto)
                return texto
            return f"A OpenAI respondeu com erro {r.status_code}, senhor."
        except Exception as e:
            return f"Não consegui falar com a OpenAI: {e}"

    def executar_nuvem_claude(self, prompt: str, system_instruction: str = "") -> str:
        chave = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not chave or "sua_chave" in chave:
            return "A chave ANTHROPIC_API_KEY não está configurada no .env, senhor."
        
        tools, mapa = self._obter_ferramentas_claude()
        payload = {
            "model": self.anthropic_model,
            "max_tokens": 1024,
            "system": system_instruction or "Você é o J.A.R.V.I.S.",
            "messages": self._montar_mensagens(prompt)
        }
        if tools:
            payload["tools"] = tools

        try:
            r = self._http.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": chave, "anthropic-version": "2023-06-01"},
                json=payload,
                timeout=(3, 30),
            )
            if r.status_code == 200:
                resp_json = r.json()
                content_blocks = resp_json.get("content", [])
                tool_uses = [b for b in content_blocks if b.get("type") == "tool_use"]
                
                # Execução de ferramentas no Claude (Tool Use)
                if tool_uses:
                    msgs = self._montar_mensagens(prompt)
                    msgs.append({"role": "assistant", "content": content_blocks})
                    tool_results = []
                    for tu in tool_uses:
                        fn_name = tu.get("name")
                        fn_args = tu.get("input") or {}
                        fn = mapa.get(fn_name)
                        try:
                            res = fn(**fn_args) if fn else f"Ferramenta {fn_name} desconhecida."
                        except Exception as e_fn:
                            res = f"Erro em {fn_name}: {e_fn}"
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": tu["id"],
                            "content": str(res)
                        })
                    msgs.append({"role": "user", "content": tool_results})
                    r2 = self._http.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={"x-api-key": chave, "anthropic-version": "2023-06-01"},
                        json={"model": self.anthropic_model, "max_tokens": 1024,
                              "system": system_instruction or "Você é o J.A.R.V.I.S.",
                              "messages": msgs},
                        timeout=(3, 30),
                    )
                    if r2.status_code == 200:
                        texto = ""
                        for b in r2.json().get("content", []):
                            if b.get("type") == "text":
                                texto += b.get("text", "")
                        self._registrar(prompt, texto.strip())
                        return texto.strip()

                texto = "".join(b.get("text", "") for b in content_blocks if b.get("type") == "text").strip()
                self._registrar(prompt, texto)
                return texto
            return f"A Anthropic respondeu com erro {r.status_code}, senhor."
        except Exception as e:
            return f"Não consegui falar com a Anthropic: {e}"

    # ---------------------------------------------------------------- status
    def obter_status(self, check_ollama: bool = False) -> dict:
        """Por padrão NÃO faz rede (o roteamento de cada comando só precisa do modo)."""
        st = {"modo": self.ai_mode, "provedor_nuvem": self.cloud_provider,
              "modelo_local": self.local_model, "url_ollama": self.ollama_url}
        if check_ollama:
            st["ollama_online"] = self.status_ollama()["online"]
        return st


ai_router = AIRouter()
