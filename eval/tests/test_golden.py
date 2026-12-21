import importlib.util
from pathlib import Path

_PATH = Path(__file__).parents[1] / "golden" / "validar.py"
_SPEC = importlib.util.spec_from_file_location("validar_golden", _PATH)
assert _SPEC and _SPEC.loader
validar = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(validar)


def test_golden_set_bem_formado() -> None:
    assert validar.erros_de_estrutura(validar.carregar()) == []


def test_pergunta_nao_entrega_que_e_de_recusa() -> None:
    for pergunta in validar.carregar()["perguntas"]:
        assert "recusa" not in pergunta["pergunta"].casefold(), pergunta["id"]
