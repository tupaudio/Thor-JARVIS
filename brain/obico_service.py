"""
Integração do Tupã / J.A.R.V.I.S. com o Obico (vigia de falhas de impressão 3D por IA).
- Somente leitura: usa a API para apps do Obico com um token OAuth de escopo 'read'.
- Informa se o agente do Raspberry está conectado, o nível de risco de falha, alertas e as últimas impressões.

Configuração no brain/.env:
    OBICO_URL=http://127.0.0.1:3334
    OBICO_API_TOKEN=token_oauth_somente_leitura
    OBICO_PRINTER_ID=            (opcional; sem ele usa a primeira impressora)
"""

import os
from datetime import datetime

import requests
from dotenv import load_dotenv


load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))


class ObicoService:
    def __init__(self):
        self.url = os.getenv("OBICO_URL", "").strip().rstrip("/")
        self.token = os.getenv("OBICO_API_TOKEN", "").strip()
        self.printer_id = os.getenv("OBICO_PRINTER_ID", "").strip()

    def is_configured(self) -> bool:
        return bool(self.url and self.token)

    def _get(self, caminho: str, params: dict = None, timeout: float = 6.0):
        r = requests.get(
            f"{self.url}{caminho}",
            params=params,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=timeout,
        )
        r.raise_for_status()
        dados = r.json()
        if isinstance(dados, dict) and "results" in dados:
            return dados["results"]
        return dados

    def _impressora(self) -> dict:
        impressoras = self._get("/api/v1/printers/")
        if not impressoras:
            raise ValueError("nenhuma impressora cadastrada no Obico")
        if self.printer_id:
            for impressora in impressoras:
                if str(impressora.get("id")) == self.printer_id:
                    return impressora
        return impressoras[0]

    @staticmethod
    def nivel_de_risco(normalized_p) -> str:
        """Mesmas faixas do medidor do Obico: até 0,33 tudo certo; até 0,66 suspeito; acima disso, falhando."""
        p = float(normalized_p or 0.0)
        if p > 0.66:
            return "falhando"
        if p > 0.33:
            return "suspeito"
        return "tudo certo"

    @staticmethod
    def _quando(iso: str) -> str:
        """'às 00:32' ou 'dia 14/12 às 20:44', a partir de um horário ISO em UTC."""
        try:
            momento = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone()
        except Exception:
            return ""
        if momento.date() == datetime.now().astimezone().date():
            return f"às {momento:%H:%M}"
        return f"dia {momento:%d/%m} às {momento:%H:%M}"

    def obter_resumo(self) -> dict:
        """Dicionário enxuto do que o Obico sabe da impressora. Levanta exceção se o Obico estiver inacessível."""
        impressora = self._impressora()
        atual = impressora.get("current_print") or {}
        estado = ((impressora.get("status") or {}).get("state") or {}).get("text") or ""
        return {
            "impressora": impressora.get("name") or "impressora",
            "agente_conectado": bool(impressora.get("agent_connected")),
            "estado": estado,
            "vigiando": bool(impressora.get("watching_enabled")) and not impressora.get("not_watching_reason"),
            "motivo_sem_vigia": impressora.get("not_watching_reason") or "",
            "acao_em_falha": impressora.get("action_on_failure") or "NONE",
            "risco": float(impressora.get("normalized_p") or 0.0),
            "nivel": self.nivel_de_risco(impressora.get("normalized_p")),
            "arquivo": atual.get("filename") or "",
            "inicio": atual.get("started_at") or "",
            "alerta_em": atual.get("alerted_at") or "",
            "alerta_silenciado": bool(atual.get("alert_muted_at")),
            "pausada_em": atual.get("paused_at") or "",
        }

    def obter_historico(self, quantidade: int = 3) -> str:
        try:
            impressoes = self._get("/api/v1/prints/", params={"start": 0, "limit": quantidade + 2})
        except Exception as e:
            return f"Não consegui ler o histórico do Obico: {e}"
        linhas = []
        for item in impressoes:
            fim = item.get("finished_at") or item.get("cancelled_at")
            if not fim:
                continue   # ainda em andamento
            resultado = "cancelada" if item.get("cancelled_at") else "concluída"
            alerta = ", com alerta de possível falha" if item.get("alerted_at") else ""
            linhas.append(f"{item.get('filename') or 'arquivo sem nome'}, {resultado} {self._quando(fim)}{alerta}")
            if len(linhas) >= quantidade:
                break
        if not linhas:
            return "Sem impressões anteriores registradas no Obico."
        return "Últimas impressões no Obico: " + "; ".join(linhas) + "."

    def obter_status(self, incluir_historico: bool = True) -> str:
        if not self.is_configured():
            return "Obico não configurado no .env (OBICO_URL e OBICO_API_TOKEN), senhor."
        try:
            r = self.obter_resumo()
        except Exception as e:
            return f"Não consegui consultar o Obico (servidor parado ou token inválido?): {e}"

        partes = []
        if r["agente_conectado"]:
            partes.append(f"Obico: agente da {r['impressora']} conectado.")
        else:
            partes.append(
                f"Obico: o agente da {r['impressora']} está desconectado; "
                "o Raspberry não está enviando dados nem imagens, e o que segue pode estar desatualizado."
            )

        if r["arquivo"]:
            inicio = self._quando(r["inicio"])
            partes.append(f"Acompanhando {r['arquivo']}" + (f", iniciada {inicio}." if inicio else "."))
            if r["vigiando"]:
                partes.append(f"Detecção de falhas ativa, nível {r['nivel']} (índice {r['risco'] * 100:.0f}%).")
            else:
                motivo = f" ({r['motivo_sem_vigia']})" if r["motivo_sem_vigia"] else ""
                partes.append(f"Detecção de falhas desligada{motivo}.")
            if r["alerta_em"]:
                silenciado = ", já silenciado" if r["alerta_silenciado"] else ""
                partes.append(f"O Obico emitiu alerta de possível falha {self._quando(r['alerta_em'])}{silenciado}.")
            if r["pausada_em"]:
                partes.append(f"A impressão foi pausada {self._quando(r['pausada_em'])}.")
            if r["acao_em_falha"] == "PAUSE":
                partes.append("Se detectar falha, o Obico pausa a impressão.")
            else:
                partes.append("Se detectar falha, o Obico apenas avisa, sem pausar.")
        else:
            partes.append("Nenhuma impressão em acompanhamento no momento.")

        if incluir_historico:
            partes.append(self.obter_historico())
        return " ".join(partes)


obico_service = ObicoService()


if __name__ == "__main__":
    print(obico_service.obter_status())
