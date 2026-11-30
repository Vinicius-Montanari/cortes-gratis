"""Junta as etapas: analisar -> achar candidatos -> IA filtra -> cortar.

Cada vídeo vira um "projeto" numa pasta própria em dados/projetos. O
estado fica em projeto.json, então dá pra fechar o programa e voltar depois:
o que já foi feito (transcrição, avaliação) não é refeito.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import analise, candidatos, config, corte, ferramentas
from .ia import avaliar, visao

# Peso de cada etapa na barra de progresso geral.
ETAPAS = [("analise", "Transcrevendo", 0.42), ("candidatos", "Procurando momentos", 0.02),
          ("ia", "IA filtrando", 0.12), ("visao", "Conferindo a imagem", 0.06),
          ("corte", "Cortando", 0.38)]


class Cancelado(Exception):
    """A pessoa clicou em Cancelar: para no próximo passo."""


class Projeto:
    def __init__(self, pasta: Path):
        self.pasta = pasta
        self.arquivo = pasta / "projeto.json"
        self.trava = threading.Lock()
        self.cancelar = threading.Event()   # ligado pelo botão Cancelar
        self.apagar_depois = False          # Excluir enquanto rodava: apaga quando parar
        self.dados: dict = {}
        if self.arquivo.exists():
            self.dados = json.loads(self.arquivo.read_text(encoding="utf-8"))

    @property
    def id(self) -> str:
        return self.pasta.name

    def conferir_cancelado(self) -> None:
        if self.cancelar.is_set():
            raise Cancelado()

    def salvar(self) -> None:
        if not self.pasta.exists():  # projeto excluído: não recria a pasta
            return
        with self.trava:
            tmp = self.arquivo.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.dados, ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(self.arquivo)

    def log(self, msg: str) -> None:
        linha = f"{datetime.now():%H:%M:%S} {msg}"
        self.dados.setdefault("log", []).append(linha)
        self.dados["log"] = self.dados["log"][-300:]
        self.dados["mensagem"] = msg
        self.salvar()

    def progresso(self, etapa: str):
        base = 0.0
        for nome, _rot, peso in ETAPAS:
            if nome == etapa:
                break
            base += peso
        peso = dict((n, p) for n, _r, p in ETAPAS)[etapa]
        ultimo = [0.0]

        def cb(frac: float, msg: str) -> None:
            self.conferir_cancelado()  # todo passo longo chama isto: é aqui que o Cancelar pega
            if "tentando de outro jeito" in msg:  # aviso importante: vai pro registro
                self.log(msg)
            self.dados["etapa"] = etapa
            self.dados["progresso"] = round(base + peso * max(0.0, min(frac, 1.0)), 4)
            self.dados["mensagem"] = msg
            if time.time() - ultimo[0] > 0.7:  # grava no disco no máximo ~1x por segundo
                ultimo[0] = time.time()
                self.salvar()
        return cb

    def ler(self, nome: str):
        return json.loads((self.pasta / nome).read_text(encoding="utf-8"))


def novo_projeto(entrada: str, opcoes: dict) -> Projeto:
    config.preparar_pastas()
    rotulo = Path(entrada).stem if not analise.eh_link(entrada) else entrada.rstrip("/").split("/")[-1]
    pasta = config.PASTA_PROJETOS / f"{datetime.now():%Y%m%d-%H%M%S}-{corte.slug(rotulo, 30)}"
    pasta.mkdir(parents=True)
    p = Projeto(pasta)
    p.dados = {"entrada": entrada, "opcoes": opcoes, "estado": "na fila",
               "criado": datetime.now().isoformat(timespec="seconds"),
               "progresso": 0.0, "mensagem": "Na fila", "log": [], "clipes": []}
    p.salvar()
    return p


def listar_projetos() -> list[dict]:
    config.preparar_pastas()
    saida = []
    for pasta in sorted(config.PASTA_PROJETOS.iterdir(), reverse=True):
        arq = pasta / "projeto.json"
        if arq.exists():
            try:
                d = json.loads(arq.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            saida.append({"id": pasta.name, "titulo": d.get("titulo") or d.get("entrada"),
                          "estado": d.get("estado"), "criado": d.get("criado"),
                          "clipes": len(d.get("clipes", []))})
    return saida


def rodar(p: Projeto) -> None:
    """Roda o projeto inteiro. Feito pra rodar numa thread separada."""
    cfg = config.carregar()
    op = p.dados.get("opcoes", {})
    cfg["corte"].update({k: v for k, v in op.items() if k in cfg["corte"]})
    p.dados["estado"] = "rodando"
    p.dados.pop("erro", None)
    p.log("Começando")
    try:
        if not ferramentas.caminho_ffmpeg():
            ferramentas.instalar_ffmpeg(p.progresso("analise"))

        # 1. Análise (pula se já foi feita antes)
        if not (p.pasta / "transcricao.json").exists():
            trecho = (analise.para_segundos(op.get("trecho_inicio")),
                      analise.para_segundos(op.get("trecho_fim")))
            analise.analisar(p.dados["entrada"], p.pasta, cfg, op.get("idioma") or None,
                             trecho, p.progresso("analise"))
        fonte, frases, energia = p.ler("fonte.json"), p.ler("transcricao.json"), p.ler("energia.json")
        p.dados["titulo"] = fonte.get("titulo")
        p.dados["fonte"] = fonte
        w = fonte.get("whisper", {})
        p.log(f"Transcrição pronta: {len(frases)} frases, idioma {fonte.get('idioma')}, "
              f"modelo {w.get('modelo')} na {w.get('dispositivo')}")

        # 2. Candidatos
        cc = cfg["corte"]
        if not p.dados.get("candidatos"):
            p.progresso("candidatos")(0.0, "Procurando momentos animados...")
            cands = candidatos.achar(frases, energia, cc["candidatos"], cc["dur_min"], cc["dur_max"])
            if not cands:
                raise RuntimeError("Não achei nenhum trecho com fala ou som suficiente.")
            p.dados["candidatos"] = cands
            p.log(f"{len(cands)} trechos candidatos encontrados")

        # 3. IA
        cands = p.dados["candidatos"]
        if any("nota" not in c for c in cands):
            avaliar.avaliar(cands, frases, energia, fonte, cfg, p.log, p.progresso("ia"))
            p.dados["candidatos"] = cands
            p.log(f"IA usada: {cands[0].get('ia') if cands else '-'}")

        # 3b. Conferência pela imagem (só nos que passaram pela fala)
        if cfg["visao"].get("ativo"):
            antes = sum(avaliar.passou(c, cfg) for c in cands)
            visao.conferir(cands, fonte, cfg, p.log, p.progresso("visao"))
            depois = sum(avaliar.passou(c, cfg) for c in cands)
            if antes != depois:
                p.log(f"A imagem derrubou {antes - depois} trecho(s) que tinham passado pela fala")
            p.dados["candidatos"] = cands
        escolhidos = avaliar.escolher(cands, cfg)
        for c in cands:
            c["escolhido"] = c in escolhidos
        p.log(f"{len(escolhidos)} de {len(cands)} trechos aprovados pela IA "
              f"(nota mínima {cc['nota_minima']}; "
              f"as notas da IA local já vêm com −{cc.get('ajuste_local', 1)} de ajuste)")
        if not escolhidos:
            p.dados["estado"] = "pronto"
            p.log("Nenhum trecho passou da nota mínima. Baixe a nota mínima ou "
                  "escolha trechos na lista de descartados.")
            return

        # 4. Corte
        cortar(p, [c["id"] for c in escolhidos], cfg)
        p.dados["estado"] = "pronto"
        p.dados["progresso"] = 1.0
        p.log("Pronto!")
    except Cancelado:
        p.dados["estado"] = "cancelado"
        p.log("Cancelado. Dá pra continuar depois em Tentar de novo.")
    except Exception as e:  # noqa: BLE001 - mostra qualquer erro na tela
        p.dados["estado"] = "erro"
        p.dados["erro"] = str(e)
        p.dados["detalhe_erro"] = traceback.format_exc()[-3000:]
        p.log(f"Erro: {e}")
    finally:
        p.salvar()
        liberar_placa(cfg)


def liberar_placa(cfg: dict) -> None:
    """Terminou (ou parou): tira as IAs locais da placa de vídeo na hora, em vez
    de esperar os 5 min do Ollama. Assim o agente de edição pelo MCP (ou um
    jogo, ou outro programa) pega a placa inteira logo depois do corte."""
    from . import ollama_local
    ollama_local.descarregar(cfg["ia"]["ollama"].get("url"),
                             [cfg["ia"]["ollama"].get("modelo"), cfg["visao"].get("modelo_local")])


def cortar(p: Projeto, ids: list[int], cfg: dict | None = None) -> None:
    """Monta (ou refaz) os clipes dos candidatos com esses ids."""
    cfg = cfg or config.carregar()
    op = p.dados.get("opcoes", {})
    opcoes = cfg["corte"] | {k: v for k, v in op.items() if k in cfg["corte"] or k == "credito"}
    opcoes["marca"] = cfg.get("marca")
    fonte, frases = p.ler("fonte.json"), p.ler("transcricao.json")
    opcoes["camera"] = op.get("camera") or config.camera_de(cfg, config.chave_canal(fonte))
    palavras = corte.palavras_de(frases)
    por_id = {c["id"]: c for c in p.dados["candidatos"]}
    saida = p.pasta / "clipes"
    saida.mkdir(exist_ok=True)
    clipes = {cl["id"]: cl for cl in p.dados.get("clipes", [])}
    prog = p.progresso("corte")
    for n, cid in enumerate(ids):
        p.conferir_cancelado()
        c = por_id[cid]
        antigo = clipes.get(cid)
        if antigo:  # refazendo: apaga a versão anterior
            for k in ("video", "capa", "texto", "srt"):
                if antigo.get(k):
                    (saida / antigo[k]).unlink(missing_ok=True)

        def sub(frac: float, msg: str, n=n) -> None:
            prog((n + frac) / len(ids), msg)

        arqs = corte.renderizar(fonte, c, palavras, saida, cid, opcoes, sub)
        clipes[cid] = {"id": cid, **arqs}
        c["escolhido"] = True
        p.dados["clipes"] = sorted(clipes.values(), key=lambda x: x["id"])
        p.log(f"Clipe {cid} pronto: {c.get('titulo')}")


def _normal(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(ch for ch in t if ch.isalnum())


def corrigir_legenda(p: Projeto, cid: int, trocas: list[dict]) -> int:
    """Troca palavras da transcrição dentro do clipe `cid` (ex.: o Whisper
    escreveu "DGELET" e era "the jet"). Aceita frases de várias palavras.
    Devolve quantas trocas fez. Depois é só refazer o clipe."""
    c = next((x for x in p.dados.get("candidatos", []) if x["id"] == cid), None)
    if not c:
        raise ValueError("clipe não encontrado")
    frases = p.ler("transcricao.json")
    feitas = 0
    for t in trocas:
        de = [_normal(x) for x in str(t.get("de", "")).split() if _normal(x)]
        para = str(t.get("para", "")).strip()
        if not de:
            continue
        for fr in frases:
            if fr["f"] < c["inicio"] or fr["i"] > c["fim"]:
                continue
            ws = fr.get("palavras", [])
            k = 0
            while k + len(de) <= len(ws):
                if [_normal(w["p"]) for w in ws[k:k + len(de)]] == de:
                    # A troca vira palavras separadas, dividindo o tempo entre elas
                    # (a legenda pinta uma por vez; "the jet" são duas).
                    ini, fim = ws[k]["i"], ws[k + len(de) - 1]["f"]
                    novas = para.split()
                    passo = (fim - ini) / max(len(novas), 1)
                    ws[k:k + len(de)] = [{"i": round(ini + j * passo, 2), "f": round(ini + (j + 1) * passo, 2),
                                          "p": t} for j, t in enumerate(novas)]
                    feitas += 1
                    k += max(len(novas), 1)
                    continue
                k += 1
            fr["palavras"] = [w for w in ws if w["p"]]
            fr["texto"] = " ".join(w["p"] for w in fr["palavras"])
    if feitas:
        (p.pasta / "transcricao.json").write_text(json.dumps(frases, ensure_ascii=False), "utf-8")
        p.log(f"Legenda do clipe {cid}: {feitas} troca(s)")
    return feitas


def novo_trecho(p: Projeto, inicio: float, fim: float, titulo: str = "", gancho: str = "") -> int:
    """Cria um trecho escolhido à mão (fora dos que a IA avaliou)."""
    if fim - inicio < 3:
        raise ValueError("o trecho precisa ter pelo menos 3 segundos")
    cands = p.dados.setdefault("candidatos", [])
    cid = max((c["id"] for c in cands), default=0) + 1
    cands.append({"id": cid, "inicio": round(inicio, 2), "fim": round(fim, 2), "pico": round(inicio, 1),
                  "nota": 0, "manual": True, "motivo": "trecho escolhido à mão",
                  "titulo": (titulo or f"Trecho {cid}")[:80], "gancho": gancho.strip().upper()[:50]})
    p.salvar()
    return cid


def buscar_fala(p: Projeto, texto: str, limite: int = 20) -> list[dict]:
    """Frases da transcrição que contêm `texto` (sem ligar pra acento e maiúscula)."""
    alvo = " ".join(_normal(x) for x in texto.split() if _normal(x))
    if not alvo:
        return []
    frases = p.ler("transcricao.json")
    achadas = []
    for k, fr in enumerate(frases):
        normal = " ".join(_normal(x) for x in fr["texto"].split() if _normal(x))
        if alvo in normal:
            antes = frases[k - 1]["texto"] if k else ""
            depois = frases[k + 1]["texto"] if k + 1 < len(frases) else ""
            achadas.append({"inicio": fr["i"], "fim": fr["f"], "texto": fr["texto"],
                            "antes": antes, "depois": depois})
            if len(achadas) >= limite:
                break
    return achadas


def apagar_projeto(p: Projeto) -> None:
    """Apaga a pasta do projeto inteira (clipes, transcrição, tudo)."""
    pasta = p.pasta.resolve()
    if pasta.parent != config.PASTA_PROJETOS.resolve():
        raise RuntimeError("pasta de projeto inválida")
    shutil.rmtree(pasta, ignore_errors=True)


def remover_clipe(p: Projeto, cid: int) -> None:
    saida = p.pasta / "clipes"
    restantes = []
    for cl in p.dados.get("clipes", []):
        if cl["id"] == cid:
            for k in ("video", "capa", "texto", "srt"):
                if cl.get(k):
                    (saida / cl[k]).unlink(missing_ok=True)
        else:
            restantes.append(cl)
    p.dados["clipes"] = restantes
    for c in p.dados.get("candidatos", []):
        if c["id"] == cid:
            c["escolhido"] = False
    p.salvar()
