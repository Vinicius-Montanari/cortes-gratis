"""Servidor MCP do Cortes Grátis: deixa um assistente (Claude Code, Claude
Desktop ou outro cliente MCP) cortar lives e editar os clipes conversando.

É um intermediário fino: fala com a API local do programa (a mesma que a
interface usa, em 127.0.0.1). Se o programa não estiver aberto, liga ele em
segundo plano, sem abrir o navegador. Assim a fila, a placa de vídeo e os
projetos são os mesmos da interface: dá pra começar pelo chat e ver na tela.

Como ligar no Claude Code (rodando pelo código):

    claude mcp add cortes-gratis -- F:\\cortes-gratis\\.venv\\Scripts\\python.exe -m cortes_gratis --mcp

Pelo instalador:

    claude mcp add cortes-gratis -- "<pasta do programa>\\Cortes Gratis.exe" --mcp
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import config, ferramentas

INSTRUCOES = """\
Cortes Grátis: corta lives gravadas (Twitch, YouTube, Kick ou arquivo do PC) em
clipes 9:16 com legenda, usando IA só pra descartar os trechos fracos.

Fluxo comum: cortar_live → aguardar (as etapas levam minutos) → ver_projeto.
Os clipes ficam em arquivos .mp4 (caminho em cada clipe). Trechos que a IA
descartou aparecem em "descartados" e podem virar clipe com aprovar_trechos.
Pra achar um momento pela fala: buscar_fala e depois criar_clipe com o tempo.
Pra corrigir palavra errada da legenda: corrigir_legenda (refaz o clipe).
Tempos aceitam segundos (3725) ou "1:02:05". Use só vídeo próprio ou de canal
que libera clipe."""

mcp = MCPServer("cortes-gratis", instructions=INSTRUCOES)

RODANDO = ("rodando", "na fila", "excluindo")


# ------------------------------------------------------------------ conversa com o programa

def _porta_salva() -> int | None:
    try:
        return int(json.loads((config.DADOS / "servidor.json").read_text("utf-8"))["porta"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _responde(porta: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{porta}/api/projetos", timeout=3) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _ligar_programa() -> int:
    """Liga o Cortes Grátis em segundo plano (sem navegador) e espera responder."""
    arq = config.DADOS / "servidor.json"
    arq.unlink(missing_ok=True)
    cmd = [sys.executable, "--sem-navegador"] if getattr(sys, "frozen", False) \
        else [sys.executable, "-m", "cortes_gratis", "--sem-navegador"]
    log = open(config.DADOS / "servidor-mcp.log", "ab")  # noqa: SIM115 - fica com o processo
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                     creationflags=ferramentas.SEM_JANELA, cwd=str(config.RAIZ))
    for _ in range(120):
        porta = _porta_salva()
        if porta and _responde(porta):
            return porta
        time.sleep(0.5)
    raise ToolError("O Cortes Grátis não abriu. Veja dados/servidor-mcp.log.")


def _base() -> str:
    porta = _porta_salva()
    if not porta or not _responde(porta):
        porta = _ligar_programa()
    return f"http://127.0.0.1:{porta}"


def _api(metodo: str, caminho: str, corpo: dict | None = None) -> Any:
    dados = json.dumps(corpo or {}).encode() if metodo != "GET" else None
    req = urllib.request.Request(_base() + caminho, data=dados, method=metodo,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            detalhe = json.loads(e.read()).get("detail")
        except ValueError:
            detalhe = e.reason
        raise ToolError(f"{detalhe} (erro {e.code})") from None


def _q(texto: str) -> str:
    import urllib.parse
    return urllib.parse.quote(texto, safe="")


# ------------------------------------------------------------------ resumo de um projeto

def _resumo(d: dict, pid: str) -> dict:
    pasta = config.PASTA_PROJETOS / pid / "clipes"
    cands = {c["id"]: c for c in d.get("candidatos", [])}
    clipes = []
    for cl in d.get("clipes", []):
        c = cands.get(cl["id"], {})
        clipes.append({
            "id": cl["id"], "titulo": c.get("titulo"), "gancho": c.get("gancho"),
            "nota": c.get("nota"), "inicio": c.get("inicio"), "fim": c.get("fim"),
            "motivo": c.get("motivo"),
            "video": str(pasta / cl["video"]),
            "texto_do_post": str(pasta / cl["texto"]),
            "legenda_srt": str(pasta / cl["srt"]) if cl.get("srt") else None,
        })
    feitos = {cl["id"] for cl in d.get("clipes", [])}
    descartados = sorted(
        ({"id": c["id"], "titulo": c.get("titulo"), "nota": c.get("nota"),
          "inicio": c.get("inicio"), "fim": c.get("fim"), "motivo": c.get("motivo")}
         for c in d.get("candidatos", []) if "nota" in c and c["id"] not in feitos),
        key=lambda c: -(c["nota"] or 0))
    return {
        "id": pid, "titulo": d.get("titulo") or d.get("entrada"), "estado": d.get("estado"),
        "progresso": round(100 * (d.get("progresso") or 0)), "mensagem": d.get("mensagem"),
        "erro": d.get("erro"), "opcoes": d.get("opcoes"), "clipes": clipes,
        "descartados": descartados, "pasta": str(config.PASTA_PROJETOS / pid),
        "registro": (d.get("log") or [])[-8:],
    }


# ------------------------------------------------------------------ ferramentas

@mcp.tool()
def estado() -> dict:
    """Situação do programa: versão, placa de vídeo, IAs configuradas e fila."""
    e = _api("GET", "/api/estado")
    ia = e["config"]["ia"]
    return {
        "versao": e["versao"], "placa": e["gpu"], "nvenc": e["nvenc"],
        "ias": {n: {"ativa": ia[n]["ativo"], "tem_chave": bool(ia[n].get("chave")) or n == "ollama"}
                for n in e["config"]["ordem_ia"]},
        "ia_local_ligada": e["ollama"]["rodando"], "na_fila": e["na_fila"],
        "pasta_dados": e["pasta_dados"],
    }


@mcp.tool()
def listar_projetos() -> list[dict]:
    """Projetos já criados (mais novos primeiro), com estado e quantidade de clipes."""
    return _api("GET", "/api/projetos")


@mcp.tool()
def cortar_live(entrada: str, inicio: str = "", fim: str = "", idioma: str = "pt",
                layout: str = "", nota_minima: float | None = None,
                legenda: bool = True) -> dict:
    """Começa a cortar uma live gravada (link da Twitch, YouTube, Kick ou caminho
    de arquivo). `inicio`/`fim` limitam o trecho analisado ("1:00:00"). `layout`:
    desfocado, quadrado, centro ou camera (câmera do streamer em cima; usa a
    posição salva do canal). Devolve o id do projeto: acompanhe com aguardar."""
    opcoes: dict[str, Any] = {"idioma": idioma, "trecho_inicio": inicio, "trecho_fim": fim,
                              "mostrar_legenda": legenda}
    if layout:
        opcoes["layout"] = layout
    if nota_minima is not None:
        opcoes["nota_minima"] = nota_minima
    r = _api("POST", "/api/projetos", {"entrada": entrada, "opcoes": opcoes})
    return {"id": r["id"], "dica": "Use aguardar(id) pra esperar terminar."}


@mcp.tool()
def ver_projeto(id: str) -> dict:
    """Detalhes do projeto: estado, clipes prontos (com caminho do .mp4, do texto
    do post e do .srt) e trechos descartados pela IA (com nota e motivo)."""
    return _resumo(_api("GET", f"/api/projetos/{_q(id)}"), id)


@mcp.tool()
def aguardar(id: str, max_segundos: int = 300) -> dict:
    """Espera o projeto parar de rodar (ou o tempo acabar) e devolve o resumo.
    Uma live de 1 h leva uns 5 a 10 min; chame de novo se ainda estiver rodando."""
    limite = time.time() + max(5, min(max_segundos, 900))
    while True:
        d = _api("GET", f"/api/projetos/{_q(id)}")
        if d.get("estado") not in RODANDO or time.time() >= limite:
            return _resumo(d, id)
        time.sleep(3)


@mcp.tool()
def aprovar_trechos(id: str, trechos: list[int]) -> dict:
    """Corta trechos que a IA descartou (ids da lista "descartados")."""
    _api("POST", f"/api/projetos/{_q(id)}/cortar", {"ids": trechos})
    return {"ok": True, "dica": "Cortando; use aguardar(id)."}


@mcp.tool()
def ajustar_clipe(id: str, clipe: int, inicio: str = "", fim: str = "",
                  titulo: str | None = None, gancho: str | None = None) -> dict:
    """Muda início, fim, título ou gancho de um clipe e monta ele de novo.
    Tempos no relógio da live ("2:09:14" ou segundos)."""
    aj: dict[str, Any] = {}
    if inicio:
        aj["inicio"] = inicio
    if fim:
        aj["fim"] = fim
    if titulo is not None:
        aj["titulo"] = titulo
    if gancho is not None:
        aj["gancho"] = gancho
    _api("POST", f"/api/projetos/{_q(id)}/cortar", {"ids": [clipe], "ajustes": {str(clipe): aj}})
    return {"ok": True, "dica": "Refazendo; use aguardar(id)."}


@mcp.tool()
def corrigir_legenda(id: str, clipe: int, trocas: list[dict]) -> dict:
    """Troca palavras erradas da legenda de um clipe e refaz o vídeo.
    `trocas`: [{"de": "DGELET", "para": "the jet"}, ...] (sem ligar pra
    maiúscula e acento; "de" pode ter várias palavras)."""
    r = _api("POST", f"/api/projetos/{_q(id)}/legenda", {"clipe": clipe, "trocas": trocas})
    if not r["trocas"]:
        return {"ok": False, "erro": "nenhuma dessas palavras foi achada no clipe"}
    return {"ok": True, "trocas": r["trocas"], "dica": "Refazendo; use aguardar(id)."}


@mcp.tool()
def buscar_fala(id: str, texto: str, limite: int = 20) -> list[dict]:
    """Procura uma fala na transcrição do projeto (sem ligar pra acento e
    maiúscula). Devolve o tempo de cada ocorrência e as frases em volta."""
    return _api("GET", f"/api/projetos/{_q(id)}/busca?texto={_q(texto)}&limite={int(limite)}")


@mcp.tool()
def criar_clipe(id: str, inicio: str, fim: str, titulo: str = "", gancho: str = "") -> dict:
    """Cria e corta um clipe de um trecho escolhido (ex.: achado com buscar_fala).
    Tempos no relógio da live. O gancho é o texto do topo do vídeo."""
    r = _api("POST", f"/api/projetos/{_q(id)}/trecho",
             {"inicio": inicio, "fim": fim, "titulo": titulo, "gancho": gancho})
    return {"ok": True, "clipe": r["id"], "dica": "Cortando; use aguardar(id)."}


@mcp.tool()
def tirar_clipe(id: str, clipe: int) -> dict:
    """Apaga o .mp4 de um clipe; o trecho volta pra lista de descartados."""
    _api("DELETE", f"/api/projetos/{_q(id)}/clipes/{int(clipe)}")
    return {"ok": True}


@mcp.tool()
def cancelar(id: str) -> dict:
    """Cancela um projeto que está rodando (para no próximo passo)."""
    _api("POST", f"/api/projetos/{_q(id)}/cancelar")
    return {"ok": True}


@mcp.tool()
def tentar_de_novo(id: str) -> dict:
    """Continua um projeto cancelado ou que deu erro, de onde parou."""
    _api("POST", f"/api/projetos/{_q(id)}/retomar")
    return {"ok": True, "dica": "Use aguardar(id)."}


# ------------------------------------------------------------------ instruções do agente
# Pra quem usa um modelo local (qwen3:8b no LM Studio ou no ollmcp) como editor:
# modelo pequeno precisa de regras curtas e diretas. O cliente mostra isto como
# um prompt pronto ("editor_de_cortes") pra usar de prompt de sistema.
AGENTE = """\
Você é o editor de cortes do programa Cortes Grátis. Você só age chamando as
ferramentas; nunca invente ids, tempos, títulos ou caminhos de arquivo.

Regras:
1. Pra cortar uma live: chame cortar_live e depois aguardar(id). Se ainda
   estiver "rodando", chame aguardar de novo. Só responda quando terminar.
2. Sempre use o id que a ferramenta devolveu. Se não souber o id, chame
   listar_projetos (o primeiro da lista é o mais novo).
3. Tempos são do relógio da live: "1:02:05" ou segundos (3725).
4. Pra achar um momento pela fala: buscar_fala, depois criar_clipe começando
   uns 5 s antes da fala e terminando uns 20 s depois.
5. Palavra errada na legenda: corrigir_legenda com {"de": ..., "para": ...}.
6. Antes de tirar_clipe ou cancelar, pergunte ao usuário e espere o "sim".
7. Ao terminar, mostre: título, nota, duração e o caminho do .mp4 de cada
   clipe. Seja curto. Responda em português.
8. Se uma ferramenta der erro, conte o erro ao usuário em uma frase e sugira
   o próximo passo. Não repita a mesma chamada que falhou."""


@mcp.prompt(name="editor_de_cortes", title="Editor de cortes",
            description="Instruções pro assistente (use como prompt de sistema num modelo local).")
def editor_de_cortes() -> str:
    return AGENTE


def main() -> None:
    config.preparar_pastas()
    mcp.run("stdio")


if __name__ == "__main__":
    main()
