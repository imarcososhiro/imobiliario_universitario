"""Lê o CSV do scraper e prepara os imóveis para o dashboard."""
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import streamlit as st

from app.bairros import padronizar_bairro
from app.metricas import adicionar_metricas, medir_distancia

CAMINHO_CSV = Path(__file__).resolve().parent.parent / "dados" / "imoveis.csv"
VALOR_MAXIMO = 8000  # Teto do projeto para o valor total (aluguel + condomínio + IPTU)
# Kitnets e studios às vezes vêm sem nº de dormitórios no site, mas têm um cômodo
SUBTIPOS_DE_UM_DORMITORIO = "kitchnet|kitnet|studio|flat"
DORMITORIOS_OU_MAIS = 4  # a opção "4+" do filtro
IMOBILIARIAS = {"cardinali": "Cardinali", "roca": "Roca"}  # valor da coluna `fonte` -> nome para mostrar

# Possível duplicata: a mesma casa ou apartamento anunciado por duas imobiliárias. O critério é
# o mesmo bairro e nº de quartos, com área e total por mês parecidos (diferença relativa até:)
TOLERANCIA_AREA = 0.03
TOLERANCIA_TOTAL = 0.05


@st.cache_data(ttl=3600, show_spinner=False)
def carregar_imoveis(caminho: Path = CAMINHO_CSV) -> pd.DataFrame:
    """Imóveis para morar disponíveis na cidade toda, com bairro padronizado e as métricas.

    Fica em cache por 1 hora: o CSV só muda uma vez por dia.
    """
    df = pd.read_csv(caminho)
    df["bairro"] = df["bairro"].map(padronizar_bairro)
    # Fica de fora o que não dá para alugar ou comparar: aluguel "Consulte-nos" (sem total), imóvel só
    # comercial e imóvel reservado (já tem alguém negociando, mesmo que ainda apareça no site)
    reservado = df["situacao"].fillna("").str.upper().str.startswith("RESERVADO")
    df = df[df["total_mensal"].notna() & (df["total_mensal"] <= VALOR_MAXIMO)
            & (df["finalidade"].fillna("") != "Comercial") & ~reservado].copy()

    um_comodo = df["subtipo"].str.lower().str.contains(SUBTIPOS_DE_UM_DORMITORIO, na=False)
    df.loc[um_comodo & df["dormitorios"].isna(), "dormitorios"] = 1
    df["coletado_em"] = pd.to_datetime(df["coletado_em"]).dt.date
    return marcar_duplicatas(adicionar_metricas(df))



def imobiliarias_desatualizadas(df: pd.DataFrame) -> dict[str, object]:
    """Nome da imobiliária -> data dos anúncios dela, para as que ficaram para trás da coleta mais recente.

    Acontece quando o site de uma imobiliária não pôde ser lido: o scraper mantém os
    imóveis da última coleta que deu certo, com a data dela.
    """
    if df.empty:
        return {}
    ultima_por_fonte = df.groupby("fonte")["coletado_em"].max()
    atrasadas = ultima_por_fonte[ultima_por_fonte < ultima_por_fonte.max()]
    return {IMOBILIARIAS.get(fonte, fonte): dia for fonte, dia in atrasadas.items()}


def marcar_duplicatas(df: pd.DataFrame) -> pd.DataFrame:
    """Acrescenta `duplicata_de`: a outra imobiliária (ou outras) que parece anunciar o mesmo imóvel.

    Só avisa, nunca junta os anúncios: a área e o preço parecidos podem ser coincidência (dois
    apartamentos iguais no mesmo prédio, por exemplo). Sem área ou nº de quartos, não compara.
    """
    colunas = ["fonte", "bairro", "dormitorios", "area_m2", "total_mensal"]
    base = df[colunas].dropna().assign(linha=lambda t: t.index)
    pares = base.merge(base, on=["bairro", "dormitorios"], suffixes=("", "_outro"))

    def parecidos(coluna, tolerancia):
        maior = pares[[coluna, f"{coluna}_outro"]].max(axis=1)
        return (pares[coluna] - pares[f"{coluna}_outro"]).abs() <= tolerancia * maior

    pares = pares[(pares["fonte"] != pares["fonte_outro"]) & parecidos("area_m2", TOLERANCIA_AREA)
                  & parecidos("total_mensal", TOLERANCIA_TOTAL)]
    outras = pares.groupby("linha")["fonte_outro"].agg(lambda fontes: ", ".join(sorted(set(fontes))))
    return df.assign(duplicata_de=outras.reindex(df.index))


@dataclass
class Filtros:
    perto_de: str = "USP"                                 # de onde medir a distância: "USP", "UFSCar" ou "Rodoviária"
    distancia_max_km: float | None = None                 # None = qualquer distância
    tipo: str | None = None                               # "Apartamento", "Casa" ou None (tanto faz)
    dormitorios: list[int] = field(default_factory=list)  # vazio = todos; 4 vale "4 ou mais"
    preco_max_por_quarto: float | None = None             # None = sem limite
    imobiliarias: list[str] = field(default_factory=list)  # valores de `fonte`; vazio = todas


def aplicar_filtros(df: pd.DataFrame, filtros: Filtros) -> pd.DataFrame:
    """Os imóveis que passam pelos filtros, com a distância até o lugar escolhido em `distancia_km`."""
    df = medir_distancia(df, filtros.perto_de)
    selecao = pd.Series(True, index=df.index)
    if filtros.distancia_max_km is not None:
        selecao &= df["distancia_km"] <= filtros.distancia_max_km
    if filtros.tipo:
        selecao &= df["tipo"] == filtros.tipo
    if filtros.dormitorios:
        quatro_ou_mais = DORMITORIOS_OU_MAIS in filtros.dormitorios
        selecao &= df["dormitorios"].isin(filtros.dormitorios) | (quatro_ou_mais & (df["dormitorios"] >= DORMITORIOS_OU_MAIS))
    if filtros.preco_max_por_quarto is not None:
        selecao &= df["custo_por_dormitorio"] <= filtros.preco_max_por_quarto
    if filtros.imobiliarias:
        selecao &= df["fonte"].isin(filtros.imobiliarias)
    return df[selecao]
