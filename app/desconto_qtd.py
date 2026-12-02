"""Desconto por quantidade: "leve 5 itens ou mais e ganhe 5% no carrinho" (entra sozinho, sem código).

Regra (igual no Python e no static/js/desconto_qtd.js — mexeu num, mexa no outro):
- vem depois dos combos/promoções e antes do cupom;
- "acumula" (padrão): todas as unidades do carrinho contam e ganham o desconto, inclusive as de combo/promoção;
  sem "acumula": só contam e ganham as unidades a preço de tabela (fora de combo, Black, isca e preço mexido à mão);
- com várias regras valendo, fica a de MAIOR percentual entre as que o carrinho alcança;
- "com_cupom" desligado: a regra não vale quando o carrinho tem cupom;
- desconto = base × % arredondado no centavo (meio centavo para cima), repartido nas unidades em centavos exatos.
"""
import math

from app.models import DescontoQuantidade
from app.pedidos import agora


def validas(onde):
    hoje = agora().date()
    q = DescontoQuantidade.query.filter_by(ativo=True)
    q = q.filter_by(no_pdv=True) if onde == 'pdv' else q.filter_by(na_loja=True)
    return [r for r in q.order_by(DescontoQuantidade.id).all() if r.valido(hoje)]


def regra_dict(r):
    return {'id': r.id, 'nome': r.nome, 'minimo': r.minimo_itens, 'percentual': r.percentual,
            'acumula': r.acumula, 'com_cupom': r.com_cupom, 'titulo': r.titulo}


def a_preco_de_tabela(l):
    p = l['produto']
    return (l.get('combo_id') is None and not p.preco_normal and not p.black_isca
            and abs(l['preco'] - p.preco) <= 0.004)


def elegivel(regra, l):
    return l['preco'] > 0 and (regra.acumula or a_preco_de_tabela(l))


def _calcular(regra, linhas):
    """(unidades que contam, desconto em R$) para uma regra."""
    unidades = sum(l['qtd'] for l in linhas if elegivel(regra, l))
    base_c = sum(l['qtd'] * round(l['preco'] * 100) for l in linhas if elegivel(regra, l))
    return unidades, math.floor(base_c * regra.percentual / 100 + 0.5) / 100


def escolher(linhas, onde, tem_cupom=False):
    """Melhor regra que o carrinho alcança: (regra, desconto) ou (None, 0.0)."""
    melhor = (None, 0.0)
    for r in validas(onde):
        if tem_cupom and not r.com_cupom:
            continue
        unidades, desconto = _calcular(r, linhas)
        if unidades >= r.minimo_itens and desconto > 0 and (melhor[0] is None or r.percentual > melhor[0].percentual):
            melhor = (r, desconto)
    return melhor


def aplicar(linhas, onde, tem_cupom=False):
    """Escolhe e reparte o desconto nas unidades. Devolve (linhas novas, regra, desconto).
    Cada linha guarda 'preco_ref' (o preço antes deste desconto) para o cupom saber o que estava em promoção."""
    from app.cupons import distribuir
    linhas = [dict(l, preco_ref=l.get('preco_ref', l['preco'])) for l in linhas]
    regra, desconto = escolher(linhas, onde, tem_cupom)
    if regra is None:
        return linhas, None, 0.0
    return distribuir(None, linhas, desconto, pode=lambda l: elegivel(regra, l)), regra, desconto
