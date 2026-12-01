"""Avalia a alocação de geração distribuída no alimentador IEEE de 123 barras."""

import argparse
from collections import Counter
from itertools import product
import math
from pathlib import Path
import random

# Preserva a ordem em que as cargas eram percorridas no modelo original.
# Cada linha contém os três valores de potência ativa do estudo para uma carga.
CENARIOS_POR_CARGA = {
    "s47": (102.82694432, 144.71157517, 164.45637723),
    "s48": (111.96471915, 216.83152444, 287.73169659),
    "s64b": (42.28066523, 47.77092024, 71.50747421),
    "s66c": (72.39237627, 89.65077851, 39.06463667),
    "s76a": (92.13744082, 120.34920211, 146.9124964),
}
POTENCIA_GD_KW = 200
TENSAO_MIN_PU = 0.90
TENSAO_MAX_PU = 1.10


def resolver(dss):
    """Resolve o fluxo de potência e informa se houve convergência."""
    dss.solution_solve()
    return bool(dss.solution_read_converged())


def buscar_barramento(dss, barramentos, iteracoes, populacao, rng):
    """Minimiza a perda ativa em kW com uma versão discreta do WOA."""
    posicoes = rng.choices(barramentos, k=populacao)
    melhor_barra = None
    melhor_perda = math.inf
    perdas_avaliadas = {}

    for iteracao in range(iteracoes):
        for barra in posicoes:
            # Todas as avaliações deste cache pertencem ao mesmo cenário.
            if barra not in perdas_avaliadas:
                dss.text(f"Edit Generator.GD Bus1={barra} kW={POTENCIA_GD_KW}")
                if not resolver(dss):
                    raise RuntimeError(f"Fluxo com GD na barra {barra} não convergiu.")

                # O modelo pode retornar zero para nós desenergizados.
                tensoes = [v for v in dss.circuit_all_bus_vmag_pu() if v > 0]
                perda = math.inf
                if tensoes and min(tensoes) >= TENSAO_MIN_PU and max(tensoes) <= TENSAO_MAX_PU:
                    perda = dss.circuit_losses()[0] / 1000
                perdas_avaliadas[barra] = perda

            if perdas_avaliadas[barra] < melhor_perda:
                melhor_barra = barra
                melhor_perda = perdas_avaliadas[barra]

        a = 2 * (1 - iteracao / iteracoes)
        novas_posicoes = []
        for posicao in posicoes:
            coeficiente = a * rng.uniform(-1, 1)
            escala = rng.uniform(0, 2)
            referencia = melhor_barra if melhor_barra is not None else rng.choice(posicoes)
            if rng.random() < 0.5:
                # Explora em torno de outra posição quando |A| >= 1.
                if abs(coeficiente) >= 1:
                    referencia = rng.choice(posicoes)
                distancia = abs(escala * referencia - posicao)
                proposta = referencia - coeficiente * distancia
            else:
                # Aproximação em espiral em torno da melhor solução conhecida.
                l = rng.uniform(-1 - iteracao / iteracoes, 1)
                distancia = abs(referencia - posicao)
                proposta = referencia + distancia * math.exp(l) * math.cos(2 * math.pi * l)

            # O resultado contínuo do WOA precisa corresponder a uma barra elegível.
            novas_posicoes.append(min(barramentos, key=lambda barra: abs(barra - proposta)))
        posicoes = novas_posicoes

    return melhor_barra, melhor_perda


def simular(dss, arquivo_dss, iteracoes, populacao, semente):
    dss.text(f'Compile "{arquivo_dss}"')
    barras = dss.circuit_all_bus_names()
    if not barras:
        raise RuntimeError(f"Nenhum barramento foi carregado de {arquivo_dss}.")

    barramentos = []
    for nome in barras:
        if nome.isascii() and nome.isdecimal() and str(int(nome)) == nome and 1 <= int(nome) <= 610:
            dss.circuit_set_active_bus(nome)
            if 0 < dss.bus_kv_base() < 4.16 and len(dss.bus_nodes()) == 3:
                barramentos.append(int(nome))
    if not barramentos:
        raise RuntimeError("O modelo não contém barramentos elegíveis para a GD.")
    barramentos.sort()

    # A razão kvar/kW preserva o fator de potência e o sinal da potência reativa.
    razoes_reativas = {}
    dss.loads_first()
    for _ in range(dss.loads_count()):
        nome = dss.loads_read_name().lower()
        if nome in CENARIOS_POR_CARGA:
            kw = dss.loads_read_kw()
            if kw <= 0:
                raise RuntimeError(f"A carga {nome} precisa ter potência ativa positiva.")
            razoes_reativas[nome] = dss.loads_read_kvar() / kw
        dss.loads_next()
    faltantes = CENARIOS_POR_CARGA.keys() - razoes_reativas.keys()
    if faltantes:
        raise RuntimeError(f"Cargas do estudo ausentes no modelo: {', '.join(sorted(faltantes))}.")

    dss.text(f"New Generator.GD Bus1={barramentos[0]} Phases=3 kV=2.4 kW={POTENCIA_GD_KW} PF=1")
    dss.text("Set Loadmult=1.0")
    rng = random.Random(semente)
    contagem = Counter()

    # O produto cartesiano de cinco cargas com três níveis gera 243 cenários.
    for numero, cargas in enumerate(product(*CENARIOS_POR_CARGA.values()), start=1):
        # Desliga a GD para medir a referência de cada cenário.
        dss.text("Edit Generator.GD Enabled=No")
        for nome, kw in zip(CENARIOS_POR_CARGA, cargas):
            kvar = kw * razoes_reativas[nome]
            dss.text(f"Edit Load.{nome} kW={kw} kvar={kvar}")
        if not resolver(dss):
            raise RuntimeError(f"O cenário {numero} sem GD não convergiu.")

        perda_base = dss.circuit_losses()[0] / 1000
        dss.text("Edit Generator.GD Enabled=Yes")
        barra, perda = buscar_barramento(dss, barramentos, iteracoes, populacao, rng)
        if barra is None:
            print(f"Cenário {numero:03d}: nenhum candidato avaliado atendeu aos limites de tensão.")
            continue

        contagem[barra] += 1
        print(f"Cenário {numero:03d}: barra {barra}, perdas {perda_base:.3f} → {perda:.3f} kW.")

    return contagem


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arquivo_dss", type=Path, help="Caminho do arquivo principal .dss.")
    parser.add_argument("--iteracoes", type=int, default=100)
    parser.add_argument("--populacao", type=int, default=10)
    parser.add_argument("--semente", type=int, default=0)
    parser.add_argument("--grafico", action="store_true", help="Exibe uma contagem por barramento.")
    args = parser.parse_args()

    arquivo = args.arquivo_dss.expanduser().resolve()
    if not arquivo.is_file():
        parser.error(f"Arquivo OpenDSS não encontrado: {arquivo}")
    if args.iteracoes < 1 or args.populacao < 1:
        parser.error("O número de iterações e o tamanho da população devem ser positivos.")

    # Usa a API DSSDLL empregada no código original.
    import py_dss_interface

    contagem = simular(
        py_dss_interface.DSSDLL(), arquivo, args.iteracoes, args.populacao, args.semente
    )
    for barra, total in contagem.most_common():
        print(f"Barra {barra}: {total} cenários")

    if args.grafico and contagem:
        import matplotlib.pyplot as plt

        barras = sorted(contagem)
        plt.bar([str(barra) for barra in barras], [contagem[barra] for barra in barras])
        plt.xlabel("Barramento")
        plt.ylabel("Número de cenários")
        plt.title("Barramentos selecionados pelo WOA")
        plt.tight_layout()
        plt.show()


if __name__ == "__main__":
    main()
