"""Baixa uma página do site e salva uma versão enxuta em tests/fixtures/ para os testes.

Uso: python -m tests.salvar_fixture <url> <nome> [imobiliária]   (padrão: cardinali)

Útil quando o site muda: salve a página que quebrou, escreva um teste com ela
e ajuste o parser até o teste passar.
"""
import sys
from pathlib import Path

from bs4 import BeautifulSoup, Comment

from scraper.download import baixar, criar_cliente

PASTA = Path(__file__).parent / "fixtures"


def enxugar(html: str, sem_classes: bool = False) -> str:
    """Tira o que o parser não usa (CSS, SVG, scripts) para a fixture ficar pequena.

    sem_classes: tira também o atributo class (o parser da Roca não usa classes, e o site
    novo dela tem dezenas por elemento).
    """
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["style", "svg", "noscript", "iframe", "link"]):
        tag.decompose()
    for script in soup.find_all("script"):
        if script.get("type") != "application/ld+json":
            script.decompose()
    for comentario in soup.find_all(string=lambda texto: isinstance(texto, Comment)):
        comentario.extract()
    if sem_classes:
        for tag in soup.find_all(class_=True):
            del tag["class"]
    return str(soup)


def main() -> None:
    url, nome = sys.argv[1], sys.argv[2]
    imobiliaria = sys.argv[3] if len(sys.argv) > 3 else "cardinali"
    with criar_cliente() as cliente:
        html = baixar(cliente, url)
    destino = PASTA / imobiliaria / f"{nome}.html"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(enxugar(html, sem_classes=imobiliaria == "roca"), encoding="utf-8")
    print(f"{destino} ({destino.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
