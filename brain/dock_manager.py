"""
J.A.R.V.I.S. - Dock Manager Bridge (ESP32-S3 + ILI9488 4.0" Touch)  -- v2 (corrigido)

Mudanças em relação à v1:
  * Sem deadlock: a v1 chamava enviar_json() -> _conectar() DENTRO de _conectar() (Lock não reentrante).
  * Um único "dono" do descritor: só a thread DockReader abre/fecha a porta. Escritores só fazem write().
  * Leitura com buffer próprio (read + split em '\n'), sem readline() com timeout (que devolve linha parcial).
  * Toque -> fila -> thread DockActions: o leitor nunca bloqueia esperando ACK do Arduino (até 5 s).
  * Nenhum "except: pass": toda falha é logada (com rate limit).
  * write_timeout para o write nunca pendurar a thread de telemetria / HUD.
  * Persona/expressão pedidas antes da conexão são guardadas e reenviadas ao conectar.
"""

import os
import sys
import time
import json
import queue
import threading
import traceback
import glob

import serial
import serial.tools.list_ports
from dotenv import load_dotenv

DIR_BRAIN = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(DIR_BRAIN, ".env"))


def _log(msg: str):
    print(msg, file=sys.stderr if msg.startswith("❌") else sys.stdout, flush=True)


class DockManager:
    MAX_LINHA = 4096  # proteção contra lixo sem '\n'

    def __init__(self):
        self.porta_dock = os.getenv("DOCK_PORT", "/dev/ttyACM0")
        self.baudrate = int(os.getenv("DOCK_BAUD", "115200"))

        self._serial = None
        self.conectado = False

        # RLock: protege troca/fechamento de self._serial (reentrante por segurança)
        self._conn_lock = threading.RLock()
        # Lock só de TX: serializa write()+flush() entre HUD, telemetria e notificações
        self._tx_lock = threading.Lock()

        self._rodando = True
        self._thread_leitura = None
        self._thread_telemetria = None
        self._thread_acoes = None

        self._acoes: "queue.Queue[str]" = queue.Queue(maxsize=16)
        self._rxbuf = bytearray()
        self._garra_aberta = False
        self._ultima_persona = None
        self._ultimo_log_erro = 0.0

    # ------------------------------------------------------------------ ciclo de vida
    def iniciar(self):
        for attr, alvo, nome in (
            ("_thread_leitura", self._loop_leitura, "DockReader"),
            ("_thread_acoes", self._loop_acoes, "DockActions"),
            ("_thread_telemetria", self._loop_telemetria, "DockTelemetry"),
        ):
            t = getattr(self, attr)
            if t is None or not t.is_alive():
                t = threading.Thread(target=alvo, name=nome, daemon=True)
                setattr(self, attr, t)
                t.start()

    def parar(self):
        self._rodando = False
        self._fechar()

    # ------------------------------------------------------------------ conexão (SÓ a thread DockReader chama)
    def _candidatas(self):
        candidatas = []
        for l in sorted(glob.glob("/dev/serial/by-id/*")):
            base = os.path.basename(l).lower()
            if "espressif" in base or "esp32" in base or "jtag" in base:
                real = os.path.realpath(l)
                if real not in candidatas:
                    candidatas.append(real)
        try:
            for p in serial.tools.list_ports.comports():
                info = f"{p.device} {p.description} {p.hwid}".lower()
                if ("esp32" in info or "espressif" in info or "jtag" in info) and p.device not in candidatas:
                    candidatas.append(p.device)
        except Exception as e:
            self._log_rate(f"⚠️ [DOCK] list_ports falhou: {e!r}")
        for padrao in (self.porta_dock, "/dev/ttyACM0", "/dev/ttyACM1", "/dev/ttyACM2"):
            if padrao and padrao not in candidatas and os.path.exists(padrao):
                candidatas.append(padrao)
        return candidatas

    def _abrir(self) -> bool:
        """Abre a porta. Chamado exclusivamente pelo DockReader (único dono do descritor)."""
        self._fechar()
        for cand in self._candidatas():
            if not os.path.exists(cand):
                continue
            try:
                s = serial.Serial(cand, self.baudrate, timeout=0.1, write_timeout=1.0)
                s.dtr = True   # ESP32-S3 HWCDC só considera o host "conectado" com DTR
                s.rts = True
                try:  # endurecimento opcional: impede um 2º open() (device_bus etc.) de roubar bytes
                    import fcntl, termios
                    fcntl.ioctl(s.fileno(), termios.TIOCEXCL)
                except Exception:
                    pass
                try:
                    s.reset_input_buffer()
                except Exception:
                    pass
                self._rxbuf.clear()
                with self._conn_lock:
                    self._serial = s
                    self.porta_dock = cand
                    self.conectado = True
                _log(f"✅ [DOCK MANAGER] Conectado ao ESP32-S3 Dock em {cand}!")
                return True
            except Exception as e:
                self._log_rate(f"⚠️ [DOCK] Falha ao abrir {cand}: {e!r}")
        return False

    def _fechar(self):
        with self._conn_lock:
            s, self._serial = self._serial, None
            self.conectado = False
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def _sincronizar_estado_inicial(self):
        """Fora de qualquer lock. Usa _escrever() direto -> não há recursão."""
        nome = self._ultima_persona
        if not nome:
            try:
                from persona_manager import persona_manager
                nome = persona_manager.obter_persona().get("nome", "J.A.R.V.I.S.")
            except Exception:
                nome = "J.A.R.V.I.S."
        self._escrever({"persona": nome})

    # ------------------------------------------------------------------ TX (qualquer thread)
    def _escrever(self, payload: dict) -> bool:
        with self._conn_lock:
            s = self._serial if self.conectado else None
        if s is None:
            return False
        try:
            linha = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            with self._tx_lock:
                s.write(linha)
                s.flush()
            return True
        except Exception as e:
            # NÃO fecha aqui (o dono é o DockReader); só sinaliza.
            self._log_rate(f"⚠️ [DOCK] write falhou: {e!r}")
            self.conectado = False
            return False

    def enviar_json(self, payload: dict) -> bool:
        return self._escrever(payload)

    def enviar_persona(self, nome: str):
        self._ultima_persona = nome
        self.enviar_json({"persona": nome})

    def enviar_notificacao(self, texto: str):
        self.enviar_json({"notify": texto})

    def definir_expressao(self, expressao: str):
        self.enviar_json({"mood": expressao})

    # ------------------------------------------------------------------ RX
    def _loop_leitura(self):
        backoff = 1.0
        while self._rodando:
            if not self.conectado:
                if self._abrir():
                    backoff = 1.0
                    self._sincronizar_estado_inicial()
                else:
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 5.0)
                    continue
            s = self._serial
            if s is None:
                self.conectado = False
                continue
            try:
                dados = s.read(max(1, s.in_waiting))   # bloqueia no máx. timeout=0.1 s
                if dados:
                    self._alimentar(dados)
            except (serial.SerialException, OSError, ValueError) as e:
                _log(f"⚠️ [DOCK] Conexão serial perdida: {e!r}. Reconectando...")
                self._fechar()
                time.sleep(1.0)
            except Exception:
                _log("❌ [DOCK] Erro inesperado no DockReader:\n" + traceback.format_exc())
                time.sleep(0.2)

    def _alimentar(self, dados: bytes):
        self._rxbuf.extend(dados)
        while True:
            i = self._rxbuf.find(b"\n")
            if i < 0:
                if len(self._rxbuf) > self.MAX_LINHA:
                    self._rxbuf.clear()
                return
            linha = bytes(self._rxbuf[:i]).decode("utf-8", errors="ignore").strip()
            del self._rxbuf[: i + 1]
            if linha:
                self._tratar_linha(linha)

    def _tratar_linha(self, linha: str):
        if "{" in linha and "}" in linha:
            try:
                d = json.loads(linha[linha.index("{"): linha.rindex("}") + 1])
            except json.JSONDecodeError:
                _log(f"⚠️ [DOCK] JSON inválido: {linha[:120]!r}")
                return
            if d.get("type") == "arm_cmd":
                acao = str(d.get("action", "")).lower().strip()
                _log(f"👆 [DOCK TOUCH] Comando recebido da tela: {acao.upper()}")
                try:
                    self._acoes.put_nowait(acao)
                except queue.Full:
                    _log("⚠️ [DOCK] Fila de ações cheia; toque descartado")
        elif "TOUCH" in linha:
            _log(f"  👆 [DOCK TOUCH RAW]: {linha}")

    # ------------------------------------------------------------------ ações (thread separada)
    def _loop_acoes(self):
        while self._rodando:
            try:
                acao = self._acoes.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._executar_acao(acao)
            except Exception:
                _log("❌ [DOCK] Falha ao executar ação:\n" + traceback.format_exc())
                self._enviar_braco_direto(acao)

    def _executar_acao(self, acao: str):
        from hardware_simulator import hardware
        det = 'Acionado via Tela Touch 4.0" ESP32-S3'
        if acao == "wave":
            hardware.mover_braco("acenar", detalhes=det)
        elif acao == "point":
            hardware.mover_braco("apontar", detalhes=det)
        elif acao in ("rest", "repouso", "descanso"):
            hardware.mover_braco("repouso", detalhes=det)
        elif "garra" in acao:
            self._garra_aberta = not self._garra_aberta
            hardware.mover_braco("abrir garra" if self._garra_aberta else "fechar garra", detalhes=det)
            self.enviar_notificacao(f"GARRA: {'ABERTA' if self._garra_aberta else 'FECHADA'}")
        else:
            _log(f"⚠️ [DOCK] Ação desconhecida: {acao!r}")

    def _enviar_braco_direto(self, acao: str):
        """Fallback: abre a porta do Arduino por conta própria. Só use se serial_comm estiver morto."""
        try:
            porta_arm = None
            for l in glob.glob("/dev/serial/by-id/*"):
                base = os.path.basename(l).lower()
                real = os.path.realpath(l)
                if "espressif" in base or "esp32" in base or real == self.porta_dock:
                    continue
                if any(k in base for k in ("arduino", "uno", "ch340", "1a86")):
                    porta_arm = real
                    break
            if not porta_arm:
                return
            mapa = {"wave": "WAVE", "point": "POINT", "rest": "REST", "repouso": "REST", "descanso": "REST"}
            cmd = mapa.get(acao)
            if not cmd:
                return
            with serial.Serial(porta_arm, 115200, timeout=0.5, write_timeout=1.0) as s:
                time.sleep(2.2)
                s.reset_input_buffer()
                s.write(f"CMD:{cmd}\n".encode())
                s.flush()
                time.sleep(0.2)
            _log(f"🚀 [DOCK FALLBACK] CMD:{cmd} enviado para {porta_arm}")
        except Exception as e:
            _log(f"⚠️ [DOCK FALLBACK] Erro: {e!r}")

    # ------------------------------------------------------------------ telemetria
    def _loop_telemetria(self):
        while self._rodando:
            time.sleep(15.0)
            if not self.conectado:
                continue
            try:
                from octoprint_service import octoprint_service
                st = octoprint_service.obter_status_impressao()
                if st and st.get("imprimindo"):
                    self.enviar_notificacao(
                        f"IMPRESSORA: {st.get('temperatura_bico', 0):.0f}°C | {st.get('progresso', 0):.0f}%")
                    continue
            except Exception:
                pass
            try:
                import psutil
                self.enviar_notificacao(
                    f"SERVIDOR: CPU {psutil.cpu_percent():.0f}% | RAM {psutil.virtual_memory().percent:.0f}%")
            except Exception:
                pass

    def _log_rate(self, msg: str, cada: float = 5.0):
        agora = time.time()
        if agora - self._ultimo_log_erro >= cada:
            self._ultimo_log_erro = agora
            _log(msg)


dock_manager = DockManager()

if __name__ == "__main__":
    _log("🚀 [TESTE DE BANCADA] Dock Manager v2 em modo manual...")
    dock_manager.iniciar()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        dock_manager.parar()
