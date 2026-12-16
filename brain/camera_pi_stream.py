"""
camera_pi_stream.py — Vídeo ao vivo da câmera Pi para o HUD, passando pelo servidor do Tupã.

Um único laço busca quadros no Raspberry enquanto houver alguém assistindo; todas as telas
recebem o mesmo quadro. Assim o Wi-Fi do Raspberry não carrega uma cópia por tela.
PRINTER_CAMERA_FPS no .env (padrão 5, de 1 a 15).
"""

import os
import threading
import time


class TransmissaoCameraPi:
    def __init__(self):
        self._cond = threading.Condition()
        self._quadro = None
        self._seq = 0
        self._espectadores = 0
        self._rodando = False

    @staticmethod
    def _fps() -> float:
        try:
            return max(1.0, min(15.0, float(os.getenv("PRINTER_CAMERA_FPS", "5"))))
        except ValueError:
            return 5.0

    def entrar(self):
        with self._cond:
            self._espectadores += 1
            if not self._rodando:
                self._rodando = True
                threading.Thread(target=self._laco, daemon=True, name="CameraPiAoVivo").start()

    def sair(self):
        with self._cond:
            self._espectadores = max(0, self._espectadores - 1)

    def aguardar(self, seq: int, timeout: float = 5.0):
        """(seq, jpeg) do próximo quadro diferente de seq, ou (seq, None) se nada chegou no prazo."""
        with self._cond:
            self._cond.wait_for(lambda: self._seq != seq, timeout=timeout)
            if self._seq != seq:
                return self._seq, self._quadro
            return seq, None

    def _laco(self):
        from octoprint_service import octoprint_service
        intervalo = 1.0 / self._fps()
        while True:
            with self._cond:
                if self._espectadores <= 0:
                    self._rodando = False
                    return
            inicio = time.monotonic()
            quadro = octoprint_service.obter_foto_camera_pi(timeout=4.0)
            if quadro:
                with self._cond:
                    self._quadro = quadro
                    self._seq += 1
                    self._cond.notify_all()
                octoprint_service._foto_pi_cache = (time.time(), quadro)
                espera = intervalo - (time.monotonic() - inicio)
                if espera > 0:
                    time.sleep(espera)
            else:
                time.sleep(1.0)


transmissao_camera_pi = TransmissaoCameraPi()
