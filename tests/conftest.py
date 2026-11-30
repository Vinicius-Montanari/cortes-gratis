"""Configuração comum dos testes."""
import pytest

from cortes_gratis import config


@pytest.fixture(autouse=True)
def cache_isolado(tmp_path, monkeypatch):
    """O cache de respostas da IA (dados/cache-ia) vai pra uma pasta temporária,
    pra os testes não gravarem nem lerem respostas de verdade."""
    monkeypatch.setattr(config, "DADOS", tmp_path)
