"""
Integração do J.A.R.V.I.S. com o OctoPrint (impressora 3D).
- Consulta estado da impressora, temperaturas e progresso do trabalho.
- Liga/desliga a tomada de segurança via plugin PSU Control (com trava: não desliga durante impressão).
- A câmera do iPhone 11 é exposta ao OctoPrint pelo Stark Dock (/camera/stream.mjpg e /camera/snapshot.jpg).

Configuração no brain/.env:
    OCTOPRINT_URL=http://IP_DO_OCTOPRINT        (ex: http://192.168.15.50)
    OCTOPRINT_API_KEY=sua_chave                 (OctoPrint > Configurações > Application Keys)
"""

import os
import sys
import time
import threading
import requests
from dotenv import load_dotenv


load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))


class OctoPrintService:
    def __init__(self):
        self.url = os.getenv("MOONRAKER_URL", os.getenv("OCTOPRINT_URL", "http://100.120.152.123:7125")).strip().rstrip("/")
        self.api_key = os.getenv("OCTOPRINT_API_KEY", "").strip()
        # Câmera Pi do Raspberry da impressora (crowsnest). Sem a variável, usa o host do Moonraker na porta 80.
        self.camera_pi_url = os.getenv("PRINTER_CAMERA_SNAPSHOT_URL", "").strip() or self._url_camera_padrao()
        self._cache_metadados = ("", 0.0, {})   # (arquivo, instante, metadados do fatiador)
        self._cache_objetos = (0.0, [])         # (instante, objetos do Klipper)
        self._foto_pi_cache = (0.0, None)       # (instante, jpeg da câmera Pi)
        self._painel_cache = (0.0, None)        # (instante, painel do HUD)
        self._lento_cache = (0.0, None)         # (instante, Obico + Raspberry + câmera)
        self._painel_lock = threading.Lock()

    def is_configured(self) -> bool:
        return bool(self.url)

    # -------------------------------------------------------------------------
    # Klipper/Moonraker: tempo do fatiador, detalhes da impressão e Raspberry
    # -------------------------------------------------------------------------
    def _url_camera_padrao(self) -> str:
        from urllib.parse import urlparse
        host = urlparse(self.url).hostname
        return f"http://{host}/webcam/?action=snapshot" if host else ""

    @staticmethod
    def _fmt_duracao(segundos) -> str:
        """Duração por extenso, própria para leitura em voz: '11 horas e 58 minutos'."""
        minutos = int(max(0.0, float(segundos)) // 60)
        horas, minutos = divmod(minutos, 60)
        partes = []
        if horas:
            partes.append(f"{horas} hora" + ("" if horas == 1 else "s"))
        if minutos or not horas:
            partes.append(f"{minutos} minuto" + ("" if minutos == 1 else "s"))
        return " e ".join(partes)

    @staticmethod
    def _num(valor: float) -> str:
        return f"{valor:.1f}".replace(".", ",")

    def _metadados_arquivo(self, nome: str, timeout: float = 4.0) -> dict:
        """Metadados que o Moonraker extrai do G-code (tempo do fatiador, camadas, filamento). Cache de 10 min por arquivo."""
        if not nome:
            return {}
        arquivo, instante, meta = self._cache_metadados
        if arquivo == nome and time.time() - instante < 600:
            return meta
        try:
            r = requests.get(f"{self.url}/server/files/metadata", params={"filename": nome},
                             headers=self._headers(), timeout=timeout)
            r.raise_for_status()
            meta = r.json().get("result", {}) or {}
        except Exception:
            return {}   # falha não entra no cache: tenta de novo na próxima consulta
        self._cache_metadados = (nome, time.time(), meta)
        return meta

    def _estimar_restante(self, arquivo: str, print_dur: float, pct: float):
        """Segundos restantes: tempo estimado pelo fatiador menos o já impresso; sem ele, o ritmo pelo progresso do arquivo."""
        try:
            estimado = float(self._metadados_arquivo(arquivo).get("estimated_time") or 0.0)
        except Exception:
            estimado = 0.0
        if estimado > print_dur:
            return int(estimado - print_dur)
        if pct > 0.5 and print_dur > 5.0:
            return int(print_dur * (100.0 - pct) / pct)
        return None

    def _objetos_klipper(self, timeout: float = 4.0) -> list:
        """Objetos do Klipper (cache de 10 min), para achar sensores sem fixar nomes no código."""
        instante, objetos = self._cache_objetos
        if objetos and time.time() - instante < 600:
            return objetos
        r = requests.get(f"{self.url}/printer/objects/list", headers=self._headers(), timeout=timeout)
        r.raise_for_status()
        objetos = r.json().get("result", {}).get("objects", []) or []
        self._cache_objetos = (time.time(), objetos)
        return objetos

    def obter_detalhes_moonraker(self, timeout: float = 4.0) -> dict:
        """Dados que só o Klipper/Moonraker tem: camada, filamento, ventilador, velocidade, sensores e previsão de término."""
        from urllib.parse import quote
        extras = [o for o in self._objetos_klipper(timeout=timeout)
                  if o.startswith(("temperature_sensor ", "filament_switch_sensor "))]
        nomes = ["print_stats", "virtual_sdcard", "gcode_move", "fan"] + extras
        r = requests.get(f"{self.url}/printer/objects/query?" + "&".join(quote(n) for n in nomes),
                         headers=self._headers(), timeout=timeout)
        r.raise_for_status()
        st = r.json().get("result", {}).get("status", {}) or {}
        ps = st.get("print_stats", {}) or {}
        gm = st.get("gcode_move", {}) or {}
        estado = (ps.get("state") or "").lower()
        ativo = estado in ("printing", "paused")
        arquivo = ps.get("filename") or ""
        meta = self._metadados_arquivo(arquivo) if arquivo else {}
        det = {"estado": estado, "imprimindo": ativo, "arquivo": arquivo}

        if ativo:
            info = ps.get("info") or {}
            atual, total = info.get("current_layer"), info.get("total_layer") or meta.get("layer_count")
            if not atual:   # o fatiador não informou a camada: estima pela altura Z
                try:
                    z = float((gm.get("gcode_position") or [0, 0, 0])[2])
                    primeira = float(meta.get("first_layer_height") or 0.0)
                    altura = float(meta.get("layer_height") or 0.0)
                    if altura > 0 and z > 0:
                        atual = max(1, int((z - primeira + 1e-6) // altura) + 1)
                except Exception:
                    atual = None
            if atual and total:
                det["camada_atual"], det["camadas_total"] = min(int(atual), int(total)), int(total)

            det["filamento_usado_m"] = float(ps.get("filament_used") or 0.0) / 1000.0
            if meta.get("filament_total"):
                det["filamento_total_m"] = float(meta["filament_total"]) / 1000.0

            pct = float((st.get("virtual_sdcard", {}) or {}).get("progress") or 0.0) * 100.0
            restante = self._estimar_restante(arquivo, float(ps.get("print_duration") or 0.0), pct)
            if restante:
                det["restante_s"] = restante
                det["termino"] = time.time() + restante

        fan = st.get("fan", {}) or {}
        if fan.get("speed") is not None:
            det["ventilador_pct"] = int(round(float(fan["speed"]) * 100))
        if gm.get("speed_factor") is not None:
            det["velocidade_pct"] = int(round(float(gm["speed_factor"]) * 100))

        sensores = {}
        for nome in extras:
            dados = st.get(nome, {}) or {}
            rotulo = nome.split(" ", 1)[1].replace("_", " ")
            if nome.startswith("temperature_sensor ") and dados.get("temperature") is not None:
                sensores[rotulo] = float(dados["temperature"])
            elif nome.startswith("filament_switch_sensor ") and dados.get("enabled", True):
                det["filamento_presente"] = bool(dados.get("filament_detected"))
        if sensores:
            det["sensores_c"] = sensores
        return det

    def obter_status_raspberry(self, timeout: float = 5.0) -> str:
        """Saúde do Raspberry Pi que roda o Klipper/Moonraker: CPU, memória, alimentação, tempo ligado, serviços e câmera Pi."""
        def consulta(caminho: str) -> dict:
            r = requests.get(f"{self.url}{caminho}", headers=self._headers(), timeout=timeout)
            r.raise_for_status()
            return r.json().get("result", {}) or {}

        try:
            proc = consulta("/machine/proc_stats")
            info = consulta("/machine/system_info").get("system_info", {}) or {}
        except Exception as e:
            return f"Não consegui consultar o Raspberry da impressora (desligado ou fora da rede?): {e}"

        modelo = (info.get("cpu_info") or {}).get("model") or "Raspberry Pi"
        partes = [f"{modelo}: online."]
        uso = (proc.get("system_cpu_usage") or {}).get("cpu")
        if proc.get("cpu_temp") is not None:
            partes.append(f"CPU a {float(proc['cpu_temp']):.0f}°C"
                          + (f" com {float(uso):.0f}% de uso." if uso is not None else "."))
        mem = proc.get("system_memory") or {}
        if mem.get("total"):
            partes.append(f"Memória em {100.0 * float(mem.get('used') or 0) / float(mem['total']):.0f}%.")
        if proc.get("system_uptime"):
            partes.append(f"Ligado há {self._fmt_duracao(proc['system_uptime'])}.")

        limite = proc.get("throttled_state") or {}
        if "bits" in limite:
            estado_pi = self._limitacao_pi(limite.get("bits"))
            if estado_pi["subtensao"]:
                partes.append("Atenção: subtensão agora; a fonte do Raspberry não está entregando 5 V suficientes.")
            elif estado_pi["subtensao_ocorreu"]:
                partes.append("Houve subtensão desde que o Raspberry ligou; vale conferir a fonte e o cabo.")
            if estado_pi["limite_termico"]:
                partes.append("Limite térmico ativo: a CPU está reduzida por calor, sem risco para a impressão.")
            elif estado_pi["cpu_reduzida"]:
                partes.append("CPU com frequência reduzida no momento.")
            if not any(estado_pi[k] for k in ("subtensao", "subtensao_ocorreu", "limite_termico", "cpu_reduzida")):
                partes.append("Sem subtensão nem limitação térmica.")

        servicos = info.get("service_state") or {}
        parados = sorted(n for n, s in servicos.items() if (s or {}).get("active_state") != "active")
        if parados:
            partes.append("Serviços parados: " + ", ".join(parados) + ".")
        elif servicos:
            partes.append("Serviços ativos: " + ", ".join(sorted(servicos)) + ".")

        try:
            klipper = consulta("/printer/info")
            if klipper.get("state") == "ready":
                partes.append("Klipper pronto.")
            elif klipper.get("state"):
                mensagem = str(klipper.get("state_message") or "").strip()[:160]
                partes.append(f"Klipper em estado {klipper['state']}: {mensagem}")
        except Exception:
            partes.append("O Klipper não respondeu ao Moonraker.")

        foto = self.obter_foto_camera_pi(timeout=timeout)
        if not foto:
            partes.append("Câmera Pi sem resposta.")
        elif self.foto_escura(foto):
            partes.append("Câmera Pi respondendo, mas com a imagem escura (luz apagada).")
        else:
            partes.append("Câmera Pi respondendo.")
        return " ".join(partes)

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["X-Api-Key"] = self.api_key
        return h

    def _query_moonraker(self, timeout: float = 4.0):
        """Consulta a API nativa do Moonraker/Klipper (/printer/objects/query) se disponível."""
        url = f"{self.url}/printer/objects/query?heater_bed&extruder&print_stats&virtual_sdcard&display_status"
        r = requests.get(url, headers=self._headers(), timeout=timeout)
        r.raise_for_status()
        data = r.json().get("result", {}).get("status", {})
        if not data:
            raise ValueError("Resposta vazia do Moonraker")
        return data

    def _get(self, path: str, timeout: float = 4.0):
        # Compatibilidade total: se chamar /api/job ou /api/printer e o servidor for Moonraker,
        # enriquece os dados com a API nativa do Klipper/Moonraker!
        if path in ("/api/job", "/api/printer"):
            try:
                st = self._query_moonraker(timeout=timeout)
                ps = st.get("print_stats", {}) or {}
                vsd = st.get("virtual_sdcard", {}) or {}
                disp = st.get("display_status", {}) or {}
                bed = st.get("heater_bed", {}) or {}
                ext = st.get("extruder", {}) or {}

                raw_state = (ps.get("state") or "standby").lower()
                state_map = {
                    "printing": "Printing",
                    "paused": "Paused",
                    "complete": "Operational",
                    "standby": "Operational",
                    "cancelled": "Operational",
                    "error": "Error",
                }
                octo_state = state_map.get(raw_state, raw_state.capitalize())

                prog_float = vsd.get("progress")
                if prog_float is None:
                    prog_float = disp.get("progress")
                pct = float(prog_float) * 100.0 if prog_float is not None else 0.0

                print_dur = float(ps.get("print_duration") or 0.0)
                time_left = None
                if raw_state in ("printing", "paused"):
                    time_left = self._estimar_restante(ps.get("filename") or "", print_dur, pct)

                fname = ps.get("filename") or ""
                if path == "/api/job":
                    return {
                        "state": octo_state,
                        "raw_klipper_state": raw_state,
                        "job": {
                            "file": {
                                "name": fname,
                                "display": fname,
                                "size": vsd.get("file_size"),
                            }
                        },
                        "progress": {
                            "completion": pct if (fname or raw_state in ("printing", "paused")) else None,
                            "filepos": vsd.get("file_position"),
                            "printTime": int(print_dur),
                            "printTimeLeft": time_left,
                        },
                    }
                elif path == "/api/printer":
                    return {
                        "state": {
                            "text": octo_state,
                            "flags": {
                                "operational": raw_state != "error",
                                "printing": raw_state == "printing",
                                "paused": raw_state == "paused",
                                "error": raw_state == "error",
                                "ready": raw_state in ("standby", "complete", "cancelled"),
                            },
                        },
                        "temperature": {
                            "tool0": {
                                "actual": ext.get("temperature"),
                                "target": ext.get("target"),
                            },
                            "bed": {
                                "actual": bed.get("temperature"),
                                "target": bed.get("target"),
                            },
                        },
                    }
            except Exception:
                pass
        r = requests.get(f"{self.url}{path}", headers=self._headers(), timeout=timeout)
        r.raise_for_status()
        return r.json()

    def _e_moonraker(self) -> bool:
        """True quando a URL é do Moonraker (Klipper), e não de um OctoPrint de verdade."""
        cache = getattr(self, "_moonraker_cache", None)
        if cache is not None:
            return cache
        try:
            r = requests.get(f"{self.url}/server/info", headers=self._headers(), timeout=3)
            self._moonraker_cache = r.ok and "klippy_state" in r.text
            return self._moonraker_cache
        except Exception:
            return ":7125" in self.url

    def _estado_klipper(self) -> str:
        try:
            return str(self._query_moonraker(timeout=4.0).get("print_stats", {}).get("state", "")).lower()
        except Exception:
            return ""

    @staticmethod
    def _erro_moonraker(r) -> str:
        try:
            return str(r.json().get("error", {}).get("message") or r.text)[:200]
        except Exception:
            return (r.text or str(r.status_code))[:200]

    def _comando_moonraker(self, endpoint: str, estados_ok: tuple, timeout: float = 45.0):
        """PAUSE/RESUME/CANCEL do Klipper estacionam o cabeçote e esperam a fila de movimentos;
        o Moonraker só responde quando a macro termina. Se o prazo estourar, confere o estado real."""
        try:
            r = requests.post(f"{self.url}{endpoint}", headers=self._headers(), timeout=timeout)
        except requests.exceptions.Timeout:
            for _ in range(15):
                if self._estado_klipper() in estados_ok:
                    return None
                time.sleep(2)
            raise RuntimeError("a impressora não confirmou o comando a tempo; confira no Mainsail")
        if not r.ok:
            raise RuntimeError(f"o Klipper recusou ({r.status_code}): {self._erro_moonraker(r)}")
        return r

    def _post(self, path: str, payload: dict, timeout: float = 5.0):
        # Com o Moonraker, os comandos de job do OctoPrint viram os endpoints nativos (sem cair no /api/job,
        # que o Moonraker não aceita por POST e só escondia o erro verdadeiro).
        if path == "/api/job" and self._e_moonraker():
            cmd = payload.get("command")
            act = payload.get("action")
            if cmd == "pause" and act == "pause":
                return self._comando_moonraker("/printer/print/pause", ("paused",))
            if cmd == "pause" and act == "resume":
                return self._comando_moonraker("/printer/print/resume", ("printing",))
            if cmd == "cancel":
                return self._comando_moonraker("/printer/print/cancel", ("cancelled", "standby", "complete"))
            raise ValueError(f"comando não suportado pelo Moonraker: {payload}")
        r = requests.post(f"{self.url}{path}", headers=self._headers(), json=payload, timeout=timeout)
        r.raise_for_status()
        return r

    def obter_status_impressao(self) -> dict:
        """Retorna dicionário estruturado para o DockManager e demais serviços."""
        try:
            job = self._get("/api/job")
            printer = self._get("/api/printer")
            estado = job.get("state", "")
            prog = (job.get("progress") or {}).get("completion") or 0.0
            arq = ((job.get("job") or {}).get("file") or {}).get("display") or ""
            t_tool = ((printer.get("temperature") or {}).get("tool0") or {}).get("actual") or 0.0
            t_bed = ((printer.get("temperature") or {}).get("bed") or {}).get("actual") or 0.0
            return {
                "imprimindo": estado in ("Printing", "Paused", "Pausing", "Resuming"),
                "estado": estado,
                "arquivo": arq,
                "progresso": prog,
                "temperatura_bico": t_tool,
                "temperatura_mesa": t_bed,
            }
        except Exception:
            return {"imprimindo": False}

    def esta_imprimindo(self) -> bool:
        """True se houver impressão em andamento (ou pausada). Em caso de erro, assume True por segurança."""
        try:
            job = self._get("/api/job")
            return job.get("state", "") in ("Printing", "Pausing", "Paused", "Resuming", "Starting")
        except Exception:
            return True

    def obter_status(self) -> str:
        if not self.is_configured():
            return "OctoPrint não configurado no .env, senhor."
        try:
            job = self._get("/api/job")
            estado = job.get("state", "desconhecido")
            prog = job.get("progress", {}) or {}
            pct = prog.get("completion")
            restante = prog.get("printTimeLeft")
            arq = (job.get("job") or {}).get("file") or {}
            nome_arq = arq.get("display") or arq.get("name") or ""

            # Consulta segura de temperaturas (409 Conflict tolerado durante operações)
            temps = {}
            try:
                printer = self._get("/api/printer")
                temps = printer.get("temperature", {}) or {}
            except Exception:
                temps = {}

            bico = temps.get("tool0", {}).get("actual")
            mesa = temps.get("bed", {}).get("actual")
            partes = [f"Impressora: {estado}."]
            if nome_arq:
                partes.append(f"Arquivo: {nome_arq}.")
            if pct is not None:
                partes.append(f"Progresso {pct:.0f}%.")
            if restante:
                partes.append(f"Restam cerca de {self._fmt_duracao(restante)}.")
            if bico is not None and mesa is not None:
                partes.append(f"Bico {bico:.0f}°C, mesa {mesa:.0f}°C.")
            try:   # detalhes que só o Klipper/Moonraker informa (o OctoPrint puro não tem)
                det = self.obter_detalhes_moonraker()
            except Exception:
                det = {}
            if det.get("camada_atual"):
                partes.append(f"Camada {det['camada_atual']} de {det['camadas_total']}.")
            if det.get("termino"):
                from datetime import datetime
                fim, hoje = datetime.fromtimestamp(det["termino"]), datetime.now().date()
                dias = (fim.date() - hoje).days
                quando = "hoje" if dias == 0 else "amanhã" if dias == 1 else f"dia {fim:%d/%m}"
                partes.append(f"Término previsto {quando} às {fim:%H:%M}.")
            if det.get("imprimindo") and det.get("filamento_usado_m") is not None:
                total = f" de {self._num(det['filamento_total_m'])}" if det.get("filamento_total_m") else ""
                partes.append(f"Filamento usado: {self._num(det['filamento_usado_m'])}{total} metros.")
            if det.get("imprimindo") and det.get("ventilador_pct") is not None:
                partes.append(f"Ventilador da peça em {det['ventilador_pct']}%.")
            if det.get("velocidade_pct") not in (None, 100):
                partes.append(f"Velocidade ajustada para {det['velocidade_pct']}%.")
            if det.get("filamento_presente") is False:
                partes.append("Atenção: o sensor não detecta filamento.")
            for rotulo, temperatura in (det.get("sensores_c") or {}).items():
                partes.append(f"{rotulo.capitalize()} {temperatura:.0f}°C.")
            return " ".join(partes)
        except Exception as e:
            return f"Não consegui consultar o OctoPrint (impressora desligada ou offline?): {e}"

    def estado_job(self) -> dict:
        """{'estado','arquivo','pct'} direto do OctoPrint. Levanta exceção se inacessível."""
        job = self._get("/api/job")
        arq = (job.get("job") or {}).get("file") or {}
        return {
            "estado": job.get("state", ""),
            "arquivo": arq.get("display") or arq.get("name") or "",
            "pct": (job.get("progress") or {}).get("completion"),
        }

    def _comando_job(self, payload: dict, ok_msg: str) -> tuple:
        try:
            self._post("/api/job", payload)
            return True, ok_msg
        except Exception as e:
            return False, f"Falha ao enviar o comando à impressora: {e}"

    def pausar_impressao(self) -> tuple:
        """Pausa EXPLÍCITA (idempotente): só age se a impressora estiver em 'Printing'."""
        if not self.is_configured():
            return False, "OctoPrint não configurado no .env."
        try:
            info = self.estado_job()
        except Exception as e:
            return False, f"Não consegui consultar a impressora: {e}"
        if info["estado"] != "Printing":
            return False, f"Nada a pausar: a impressora está em '{info['estado'] or 'estado desconhecido'}'."
        return self._comando_job({"command": "pause", "action": "pause"}, "Impressão pausada.")

    def retomar_impressao(self) -> tuple:
        """Retomada EXPLÍCITA (idempotente): só age se estiver em 'Paused'."""
        if not self.is_configured():
            return False, "OctoPrint não configurado no .env."
        try:
            info = self.estado_job()
        except Exception as e:
            return False, f"Não consegui consultar a impressora: {e}"
        if info["estado"] != "Paused":
            return False, f"Nada a retomar: a impressora está em '{info['estado'] or 'estado desconhecido'}'."
        return self._comando_job({"command": "pause", "action": "resume"}, "Impressão retomada.")

    def alternar_pausa(self) -> tuple:
        """Lê o estado e age: Printing -> pausa; Paused -> retoma; senão não faz nada."""
        if not self.is_configured():
            return False, "OctoPrint não configurado no .env."
        try:
            estado = self.estado_job()["estado"]
        except Exception as e:
            return False, f"Não consegui consultar a impressora: {e}"
        if estado == "Printing":
            return self.pausar_impressao()
        if estado == "Paused":
            return self.retomar_impressao()
        return False, f"Não há impressão ativa para pausar ou retomar (estado: '{estado or 'desconhecido'}')."

    def cancelar_impressao(self) -> tuple:
        """Cancela o trabalho ativo (só se houver um)."""
        if not self.is_configured():
            return False, "OctoPrint não configurado no .env."
        try:
            estado = self.estado_job()["estado"]
        except Exception as e:
            return False, f"Não consegui consultar a impressora: {e}"
        if estado not in ("Printing", "Paused", "Pausing", "Resuming"):
            return False, f"Nenhuma impressão ativa para cancelar (estado: '{estado or 'desconhecido'}')."
        return self._comando_job({"command": "cancel"}, "Cancelamento enviado à Ender 3.")

    def ligar_tomada(self) -> bool:
        """Liga a tomada via plugin PSU Control."""
        try:
            self._post("/api/plugin/psucontrol", {"command": "turnPSUOn"})
            return True
        except Exception as e:
            print(f"⚠️ [OCTOPRINT] Falha ao ligar a tomada: {e}")
            return False

    def desligar_tomada(self, forcar: bool = False) -> tuple:
        """Desliga a tomada via PSU Control, recusando se houver impressão em andamento."""
        if not forcar and self.esta_imprimindo():
            return False, "Impressão em andamento: desligamento bloqueado por segurança."
        try:
            self._post("/api/plugin/psucontrol", {"command": "turnPSUOff"})
            return True, "Tomada desligada."
        except Exception as e:
            return False, f"Falha ao desligar a tomada: {e}"

    def status_tomada(self):
        """True/False conforme o PSU Control, ou None se indisponível."""
        try:
            r = self._post("/api/plugin/psucontrol", {"command": "getPSUState"})
            return bool(r.json().get("isPSUOn"))
        except Exception:
            return None

    # -------------------------------------------------------------------------
    # Monitoramento Proativo com Fotos no Telegram
    # -------------------------------------------------------------------------
    def iniciar_monitoramento_telegram(self, intervalo: float = 15.0):
        """Inicia thread em background para monitorar a impressão e enviar fotos/marcos no Telegram."""
        if not self.is_configured():
            print("ℹ️ [OCTOPRINT] URL ou API Key ausente no .env. Monitoramento suspenso.")
            return
        t = threading.Thread(target=self._loop_monitoramento, args=(intervalo,), daemon=True, name="OctoPrintMonitor")
        t.start()
        print("🖨️ [OCTOPRINT] Monitoramento proativo com fotos no Telegram ativado.")

    # ---- Painel da impressora para o HUD do dock (dados estruturados, com cache)
    _ROTULOS_ESTADO = {"Printing": "IMPRIMINDO", "Paused": "PAUSADA", "Pausing": "PAUSANDO", "Resuming": "RETOMANDO",
                       "Starting": "INICIANDO", "Operational": "PRONTA", "Error": "ERRO"}
    _ROTULOS_KLIPPER = {"printing": "IMPRIMINDO", "paused": "PAUSADA", "complete": "CONCLUÍDA",
                        "cancelled": "CANCELADA", "standby": "PRONTA", "error": "ERRO"}

    @staticmethod
    def _limitacao_pi(bits) -> dict:
        """Decodifica o get_throttled do Raspberry (via Moonraker): bits 0-3 valem agora, 16-19 desde que ligou."""
        try:
            bits = int(bits or 0)
        except (TypeError, ValueError):
            bits = 0
        return {
            "subtensao": bool(bits & 0x1),
            "subtensao_ocorreu": bool(bits & 0x10000),
            "cpu_reduzida": bool(bits & 0x6),
            "limite_termico": bool(bits & 0x8),
            "limite_termico_ocorreu": bool(bits & 0x80000),
        }

    def resumo_raspberry(self, timeout: float = 4.0) -> dict:
        """Saúde do Raspberry em números, para o HUD. Levanta exceção se o Moonraker não responder."""
        def consulta(caminho: str) -> dict:
            r = requests.get(f"{self.url}{caminho}", headers=self._headers(), timeout=timeout)
            r.raise_for_status()
            return r.json().get("result", {}) or {}

        proc = consulta("/machine/proc_stats")
        servicos = (consulta("/machine/system_info").get("system_info", {}) or {}).get("service_state") or {}
        mem = proc.get("system_memory") or {}
        uso = (proc.get("system_cpu_usage") or {}).get("cpu")
        return {
            "cpu_temp": round(float(proc["cpu_temp"])) if proc.get("cpu_temp") is not None else None,
            "cpu_pct": round(float(uso)) if uso is not None else None,
            "mem_pct": round(100.0 * float(mem.get("used") or 0) / float(mem["total"])) if mem.get("total") else None,
            **self._limitacao_pi((proc.get("throttled_state") or {}).get("bits")),
            "servicos_parados": sorted(n for n, s in servicos.items() if (s or {}).get("active_state") != "active"),
        }

    def obter_foto_camera_pi_cache(self, max_age: float = 1.0):
        """Última foto da câmera Pi; só busca outra se a guardada passar de max_age segundos.
        Serve o HUD sem multiplicar pedidos ao Raspberry quando há mais de uma tela aberta."""
        instante, foto = self._foto_pi_cache
        if foto and time.time() - instante < max_age:
            return foto
        nova = self.obter_foto_camera_pi(timeout=4.0)
        if nova:
            self._foto_pi_cache = (time.time(), nova)
        return nova

    def _painel_lento(self) -> dict:
        """Parte do painel que muda devagar (Obico, Raspberry, câmera): cache de 15 s."""
        instante, dados = self._lento_cache
        if dados and time.time() - instante < 15.0:
            return dados
        dados = {}
        try:
            from obico_service import obico_service
            if obico_service.is_configured():
                r = obico_service.obter_resumo()
                dados["obico"] = {
                    "conectado": r["agente_conectado"],
                    "vigiando": r["vigiando"],
                    "nivel": r["nivel"],
                    "risco": round(r["risco"] * 100),
                    "alerta": bool(r["alerta_em"]) and not r["alerta_silenciado"],
                }
            else:
                dados["obico"] = {"configurado": False}
        except Exception:
            dados["obico"] = {"erro": True}
        try:
            dados["raspberry"] = self.resumo_raspberry()
        except Exception:
            dados["raspberry"] = {"erro": True}
        foto = self.obter_foto_camera_pi_cache(max_age=15.0)
        dados["camera"] = {"ok": bool(foto), "escura": bool(foto) and self.foto_escura(foto)}
        self._lento_cache = (time.time(), dados)
        return dados

    def _montar_painel(self) -> dict:
        painel = {"ok": True, "online": False, "imprimindo": False, "estado": "OFFLINE", "rotulo": "OFFLINE",
                  "hora": time.strftime("%H:%M:%S")}
        try:
            job = self._get("/api/job")
        except Exception:
            painel.update(self._painel_lento())
            return painel

        estado = job.get("state", "") or ""
        ativo = estado in ("Printing", "Paused", "Pausing", "Resuming")
        arq = (job.get("job") or {}).get("file") or {}
        prog = job.get("progress") or {}
        pct = float(prog.get("completion") or 0.0)
        nome_estado = (self._ROTULOS_KLIPPER.get(job.get("raw_klipper_state") or "")
                       or self._ROTULOS_ESTADO.get(estado, estado.upper() or "DESCONHECIDO"))
        painel.update({
            "online": True,
            "imprimindo": ativo,
            "estado": nome_estado,
            "rotulo": f"{nome_estado} {pct:.0f}%" if ativo else nome_estado,
            "arquivo": arq.get("display") or arq.get("name") or "",
        })
        if ativo:
            painel["progresso"] = round(pct, 1)
            restante = prog.get("printTimeLeft")
            if restante:
                from datetime import datetime
                fim, hoje = datetime.fromtimestamp(time.time() + restante), datetime.now().date()
                dias = (fim.date() - hoje).days
                quando = "hoje" if dias == 0 else "amanhã" if dias == 1 else f"{fim:%d/%m}"
                painel["restante_s"] = int(restante)
                painel["termino"] = f"{quando} {fim:%H:%M}"
        try:
            temps = self._get("/api/printer").get("temperature") or {}
            painel["bico"] = [(temps.get("tool0") or {}).get("actual"), (temps.get("tool0") or {}).get("target")]
            painel["mesa"] = [(temps.get("bed") or {}).get("actual"), (temps.get("bed") or {}).get("target")]
        except Exception:
            pass
        try:
            det = self.obter_detalhes_moonraker()
        except Exception:
            det = {}
        if det.get("camada_atual"):
            painel["camada"] = [det["camada_atual"], det["camadas_total"]]
        if det.get("filamento_usado_m") is not None:
            painel["filamento_m"] = [round(det["filamento_usado_m"], 1),
                                     round(det["filamento_total_m"], 1) if det.get("filamento_total_m") else None]
        for chave in ("ventilador_pct", "velocidade_pct", "filamento_presente", "sensores_c"):
            if det.get(chave) is not None:
                painel[chave] = det[chave]
        painel.update(self._painel_lento())
        return painel

    def obter_painel(self) -> dict:
        """Tudo o que o HUD da impressora mostra. Cache de 2 s: várias telas abertas não multiplicam as consultas."""
        instante, painel = self._painel_cache
        if painel and time.time() - instante < 2.0:
            return painel
        with self._painel_lock:
            instante, painel = self._painel_cache
            if painel and time.time() - instante < 2.0:
                return painel
            painel = self._montar_painel()
            self._painel_cache = (time.time(), painel)
            return painel

    # ---- Câmeras apontadas para a impressora: câmera Pi (Raspberry) e iPhone do dock
    def obter_foto_camera_pi(self, timeout: float = 6.0):
        """JPEG atual da câmera Pi do Raspberry da impressora (crowsnest), ou None."""
        if not self.camera_pi_url:
            return None
        try:
            r = requests.get(self.camera_pi_url, timeout=timeout)
            r.raise_for_status()
            dados = r.content
            if dados[:2] == b"\xff\xd8" and len(dados) <= 8 * 1024 * 1024:
                return dados
        except Exception:
            pass
        return None

    @staticmethod
    def brilho_medio(foto_bytes: bytes):
        """Brilho médio da imagem, de 0 (preto) a 255, ou None se não for possível medir."""
        try:
            import io
            from PIL import Image, ImageStat
            with Image.open(io.BytesIO(foto_bytes)) as img:
                return float(ImageStat.Stat(img.convert("L").resize((64, 48))).mean[0])
        except Exception:
            return None

    def foto_escura(self, foto_bytes: bytes) -> bool:
        """True quando a imagem está escura demais para se ver a peça (luz apagada)."""
        brilho = self.brilho_medio(foto_bytes)
        try:
            minimo = float(os.getenv("PRINTER_CAMERA_MIN_BRIGHTNESS", "12"))
        except ValueError:
            minimo = 12.0
        return brilho is not None and brilho < minimo

    _NOMES_CAMERAS = {"pi": "câmera Pi", "iphone": "câmera do iPhone no dock"}

    @staticmethod
    def _ordem_cameras() -> list:
        ordem = [x.strip().lower() for x in os.getenv("PRINTER_CAMERA_ORDER", "pi,iphone").split(",") if x.strip()]
        return ordem or ["pi", "iphone"]

    def obter_foto_impressora(self):
        """(jpeg, fonte) da melhor câmera apontada para a impressora, na ordem de PRINTER_CAMERA_ORDER (padrão 'pi,iphone').
        Se a primeira estiver escura e outra tiver imagem aproveitável, usa a outra; se todas estiverem escuras, devolve a primeira."""
        fontes = {"pi": self.obter_foto_camera_pi, "iphone": self._obter_foto_iphone}
        reserva = (None, "")
        for nome in self._ordem_cameras():
            capturar = fontes.get(nome)
            foto = capturar() if capturar else None
            if not foto:
                continue
            if not self.foto_escura(foto):
                return foto, nome
            if reserva[0] is None:
                reserva = (foto, nome)
        return reserva

    def _nota_camera(self, fonte: str) -> str:
        """Explica quando a foto não veio da câmera preferida."""
        preferida = self._ordem_cameras()[0]
        if fonte and fonte != preferida:
            nome = self._NOMES_CAMERAS.get(preferida, preferida)
            return f" A {nome} está escura ou fora do ar, então usei a {self._NOMES_CAMERAS.get(fonte, fonte)}."
        return ""

    def enviar_foto_impressora(self, legenda: str = "", chat_id: str = None) -> tuple:
        """Envia ao Telegram do dono a foto atual da impressora. Retorna (ok, mensagem)."""
        foto, fonte = self.obter_foto_impressora()
        if not foto:
            return False, ("Nenhuma câmera da impressora respondeu: a câmera Pi está fora do ar "
                           "e o iPhone do dock não está enviando imagem.")
        nome = self._NOMES_CAMERAS.get(fonte, fonte)
        escura = self.foto_escura(foto)
        texto = legenda or f"📷 Impressora pela {nome}. {self.obter_status()}"
        texto += self._nota_camera(fonte)
        if escura:
            texto += " A imagem está escura: a luz da impressora parece apagada."
        for caractere in ("_", "*", "`", "["):   # a legenda vai em Markdown: um '_' solto do nome do arquivo derruba o envio
            texto = texto.replace(caractere, "\\" + caractere)
        from telegram_service import telegram_service
        if not telegram_service.enviar_foto(foto, chat_id=chat_id, legenda=texto[:1000]):
            return False, "Capturei a imagem da impressora, mas o envio ao Telegram falhou."
        return True, (f"Foto da impressora enviada ao seu Telegram pela {nome}." + self._nota_camera(fonte)
                      + (" A imagem saiu escura; a luz da impressora parece apagada." if escura else ""))

    def descrever_camera(self, pergunta: str = "") -> str:
        """Olha a impressora pela câmera (Pi primeiro) e descreve a peça com o modelo de visão."""
        foto, fonte = self.obter_foto_impressora()
        if not foto:
            return ("Nenhuma câmera da impressora respondeu: a câmera Pi está fora do ar "
                    "e o iPhone do dock não está enviando imagem.")
        if self.foto_escura(foto):
            return ("A câmera da impressora está respondendo, mas a imagem está escura demais para ver a peça. "
                    "Acenda a luz da impressora, senhor.")
        try:
            import io
            from PIL import Image
            from gemini_session import gemini_session
            with Image.open(io.BytesIO(foto)) as img:
                img.load()
                prompt = pergunta or ("Esta é a câmera apontada para a impressora 3D. "
                                      "Descreva em poucas frases como estão a peça e a impressão.")
                resposta = gemini_session.gerar_com_imagem(prompt, img) or "Visão processada, senhor."
                return resposta + self._nota_camera(fonte)
        except Exception as e:
            return f"Não consegui analisar a imagem da impressora: {e}"

    def _obter_foto_camera(self):
        """Foto usada nos avisos do Telegram e na inspeção visual: câmera Pi primeiro, iPhone do dock como reserva."""
        return self.obter_foto_impressora()[0]

    def _obter_foto_iphone(self):
        """Tenta obter o JPEG mais recente da câmera remota do iPhone ou fallback local recente."""
        try:
            from camera_manager import camera_manager
            jpg = camera_manager.obter_ultimo_jpeg_remoto(max_age_sec=30.0)
            if jpg:
                return jpg
            p = camera_manager.default_photo_path
            if os.path.exists(p) and (time.time() - os.path.getmtime(p) < 60.0):
                with open(p, "rb") as f:
                    return f.read()
        except Exception:
            pass
        return None

    def verificar_falha_impressao(self, foto_bytes: bytes = None) -> dict:
        """
        Inspeciona a imagem da mesa da impressora 3D usando Gemini Vision (LP1).
        Detecta anomalias: 'espaguete' (filamento solto), 'descolamento_mesa' ou 'deslocamento_severo'.
        Retorna dicionário com {'falha_detectada': bool, 'confianca': float, 'tipo_falha': str, 'motivo': str}.
        """
        if foto_bytes is None:
            foto_bytes = self._obter_foto_camera()
        if not foto_bytes:
            return {"falha_detectada": False, "confianca": 0.0, "tipo_falha": "camera_indisponivel", "motivo": "Nenhuma imagem da câmera disponível."}

        if self.foto_escura(foto_bytes):
            return {"falha_detectada": False, "confianca": 0.0, "tipo_falha": "imagem_escura",
                    "motivo": "A imagem da câmera está escura demais para avaliar a impressão. Acenda a luz da impressora."}

        try:
            from gemini_session import gemini_session
            from PIL import Image
            import io
            import re
            import json

            img = Image.open(io.BytesIO(foto_bytes))
            prompt = (
                "Você é o módulo de inspeção de qualidade visual da impressora 3D Creality Ender 3 S1 Pro do JARVIS.\n"
                "Analise a imagem da mesa de impressão e determine se o trabalho está ocorrendo normalmente ou se ocorreu uma falha catastrófica.\n"
                "Falhas catastróficas incluem:\n"
                "- 'espaguete': filamento extrudado solto formando ninho/emaranhado caótico de fios no ar ou na mesa.\n"
                "- 'descolamento_mesa': a peça descolou da base aquecida e está solta ou sendo arrastada pelo bico.\n"
                "- 'deslocamento_severo': salto significativo de camadas que inviabiliza a peça.\n\n"
                "Se a mesa estiver vazia ou o bico estiver apenas iniciando/aquecendo, considere normal (sem falha).\n"
                "Responda ESTRITAMENTE em formato JSON puro, sem blocos markdown nem texto extra:\n"
                "{\n"
                '  "falha_detectada": false,\n'
                '  "confianca": 0.0,\n'
                '  "tipo_falha": "nenhuma",\n'
                '  "motivo": "Impressão evoluindo adequadamente."\n'
                "}"
            )
            resposta_txt = gemini_session.gerar_com_imagem(prompt, img)
            if not resposta_txt:
                return {"falha_detectada": False, "confianca": 0.0, "tipo_falha": "sem_resposta", "motivo": "Sem retorno do modelo de visão."}

            limpo = re.sub(r"^```(?:json)?\s*", "", resposta_txt.strip())
            limpo = re.sub(r"\s*```$", "", limpo)
            return json.loads(limpo)
        except Exception as e:
            return {"falha_detectada": False, "confianca": 0.0, "tipo_falha": "erro", "motivo": str(e)}

    def _notificar_telegram(self, texto: str, com_foto: bool = True):
        from telegram_service import telegram_service
        foto = self._obter_foto_camera() if com_foto else None
        if foto:
            ok = telegram_service.enviar_foto(foto, legenda=texto)
            if ok:
                return
        telegram_service.enviar_mensagem(texto)

    def _loop_monitoramento(self, intervalo: float):
        time.sleep(10)  # aguarda subida dos serviços
        imprimindo_anterior = False
        ultimo_arquivo = ""
        marcos_notificados = set()
        falhas_http = 0
        ultimo_check_visao = 0.0
        alerta_falha_emitido = False

        while True:
            try:
                time.sleep(intervalo)
                if not self.is_configured():
                    continue

                try:
                    job = self._get("/api/job")
                    falhas_http = 0
                except Exception:
                    falhas_http += 1
                    if falhas_http == 4 and imprimindo_anterior:
                        self._notificar_telegram("⚠️ *Alerta da Impressora:* OctoPrint inacessível durante impressão em andamento!", com_foto=False)
                    continue

                estado = job.get("state", "")
                arquivo_info = job.get("job", {}).get("file", {}) or {}
                nome_arquivo = arquivo_info.get("display") or arquivo_info.get("name") or "Trabalho 3D"
                prog = job.get("progress", {}) or {}
                pct = prog.get("completion")
                restante = prog.get("printTimeLeft")
                imprimindo_agora = estado in ("Printing", "Paused", "Pausing", "Resuming")

                if nome_arquivo != ultimo_arquivo:
                    ultimo_arquivo = nome_arquivo
                    marcos_notificados.clear()
                    alerta_falha_emitido = False

                # 1. Início de Impressão (ou retomada de monitoramento com job já rodando)
                if imprimindo_agora and not imprimindo_anterior:
                    imprimindo_anterior = True
                    alerta_falha_emitido = False
                    tempo_est = f"~{int(restante // 60)} min" if restante else "calculando..."
                    
                    if pct is not None and pct >= 5.0:
                        # Jarvis reiniciou com impressão já adiantada: marca marcos já passados
                        for m in (25, 50, 75):
                            if pct >= m:
                                marcos_notificados.add(m)
                        msg = (
                            f"🔄 *Monitoramento Reconectado à Impressão!*\n"
                            f"📁 *Arquivo:* `{nome_arquivo}`\n"
                            f"📊 *Progresso Atual:* {pct:.1f}%\n"
                            f"⏱️ *Restante:* {tempo_est}\n"
                            f"Estado: {estado}"
                        )
                    else:
                        marcos_notificados.clear()
                        msg = (
                            f"🚀 *Impressão Iniciada na Ender 3 S1 Pro!*\n"
                            f"📁 *Arquivo:* `{nome_arquivo}`\n"
                            f"⏱️ *Estimativa:* {tempo_est}\n"
                            f"Status: {estado}"
                        )
                    self._notificar_telegram(msg, com_foto=True)

                # 2. Marcos de Progresso (25%, 50%, 75%)
                elif imprimindo_agora and pct is not None:
                    pct_int = int(pct)
                    for marco in (25, 50, 75):
                        if pct_int >= marco and marco not in marcos_notificados:
                            marcos_notificados.add(marco)
                            tempo_rest = f"~{int(restante // 60)} min" if restante else "poucos minutos"
                            temps_str = ""
                            try:
                                printer = self._get("/api/printer")
                                t_tool = printer.get("temperature", {}).get("tool0", {}).get("actual", 0)
                                t_bed = printer.get("temperature", {}).get("bed", {}).get("actual", 0)
                                temps_str = f"\n🌡️ Bico: {t_tool:.0f}°C | Mesa: {t_bed:.0f}°C"
                            except Exception:
                                pass

                            msg = (
                                f"📊 *Progresso da Impressão: {marco}%*\n"
                                f"📁 *Arquivo:* `{nome_arquivo}`\n"
                                f"⏳ *Restante:* {tempo_rest}"
                                f"{temps_str}"
                            )
                            self._notificar_telegram(msg, com_foto=True)

                # 2.5 Verificação Visual Periódica de Falhas / Espaguete (LP1 - Gemini Vision)
                if imprimindo_agora and estado == "Printing" and pct is not None and 3.0 <= pct <= 98.0:
                    agora_ts = time.time()
                    intervalo_visao = float(os.getenv("OCTOPRINT_VISION_CHECK_SEC", "300"))
                    if (agora_ts - ultimo_check_visao >= intervalo_visao) and not alerta_falha_emitido:
                        ultimo_check_visao = agora_ts
                        foto_check = self._obter_foto_camera()
                        if foto_check:
                            try:
                                analise = self.verificar_falha_impressao(foto_check)
                                if analise.get("falha_detectada") and float(analise.get("confianca", 0.0)) >= 0.85:
                                    alerta_falha_emitido = True
                                    ok_pausa, msg_pausa = self.pausar_impressao()
                                    tipo = str(analise.get("tipo_falha", "espaguete")).replace("_", " ").upper()
                                    conf = int(float(analise.get("confianca", 0.0)) * 100)
                                    detalhes = analise.get("motivo", "Anomalia visual detectada na mesa de impressão.")
                                    linha_pausa = (
                                        "⏸️ A impressão foi *PAUSADA AUTOMATICAMENTE* para proteger sua Ender 3 e evitar desperdício."
                                        if ok_pausa else
                                        f"⚠️ *Não consegui pausar automaticamente:* {msg_pausa} Intervenha manualmente."
                                    )
                                    msg_alerta = (
                                        f"🚨 *ALERTA CRÍTICO: FALHA NA IMPRESSORA 3D!*\n\n"
                                        f"⚠️ *Tipo Detectado:* {tipo}\n"
                                        f"🔍 *Confiança Visual:* {conf}%\n"
                                        f"📝 *Diagnóstico:* {detalhes}\n\n"
                                        f"{linha_pausa}\n"
                                        f"Deseja cancelar o trabalho ou retomar?"
                                    )
                                    from dispatcher import criar_nonce
                                    nonce = criar_nonce("print_job", {"arquivo": nome_arquivo}, ttl=3600)
                                    botoes = [[{"text": "🛑 Cancelar Impressão", "callback_data": f"pj:{nonce}:c"}]]
                                    if ok_pausa:
                                        botoes[0].append({"text": "▶️ Retomar (Falso Alarme)", "callback_data": f"pj:{nonce}:r"})
                                    from telegram_service import telegram_service
                                    telegram_service.enviar_foto(foto_check, legenda=msg_alerta, botoes=botoes)
                            except Exception as e_vis:
                                print(f"⚠️ [OCTOPRINT] Erro na verificação visual de impressão: {e_vis}")

                # 3. Término da Impressão (Distinção estrita entre Conclusão 100% vs Cancelamento/Interrupção)
                elif imprimindo_anterior and not imprimindo_agora:
                    imprimindo_anterior = False
                    alerta_falha_emitido = False
                    concluida_com_sucesso = (pct is not None and pct >= 99.8) or (estado == "Done")

                    if concluida_com_sucesso:
                        if 100 not in marcos_notificados:
                            marcos_notificados.add(100)
                            tempo_total = prog.get("printTime")
                            duracao = f"~{int(tempo_total // 60)} min" if tempo_total else "concluído"
                            msg = (
                                f"🎉 *Impressão Concluída com Sucesso!*\n"
                                f"📁 *Arquivo:* `{nome_arquivo}`\n"
                                f"⏱️ *Duração:* {duracao}\n"
                                f"A mesa começará a esfriar. Parabéns pela peça, senhor!"
                            )
                            self._notificar_telegram(msg, com_foto=True)
                    else:
                        pct_str = f"{pct:.1f}%" if pct is not None else "indefinido"
                        msg = (
                            f"⚠️ *Alerta da Impressora: Impressão Interrompida / Cancelada!*\n"
                            f"📁 *Arquivo:* `{nome_arquivo}`\n"
                            f"📊 *Progresso atingido:* {pct_str}\n"
                            f"Estado final: *{estado}*"
                        )
                        self._notificar_telegram(msg, com_foto=True)

            except Exception as e:
                time.sleep(5)


octoprint_service = OctoPrintService()
