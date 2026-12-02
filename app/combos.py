"""Combos / promoções: "leve N por R$ X", o cliente escolhe entre os produtos do combo.

Regra (igual no Python e no static/js/combos.js — mexeu num, mexa no outro):
- só entram unidades vendidas a preço de tabela (preço mexido à mão no PDV = fica fora do combo);
- combos com menor preço por unidade são montados primeiro; empate = o mais antigo (menor id);
- dentro do combo entram primeiro as unidades mais caras (o cliente sempre sai ganhando);
- só monta o combo se ele sair mais barato que a soma dos preços de tabela;
- o preço do combo é dividido igualmente entre as unidades; os centavos que sobram vão para as últimas.
Cada unidade continua sendo do seu produto: baixa o estoque certo e guarda o custo certo.
"""
import re
from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for

from app import db
from app.models import Combo, DescontoQuantidade, ItemVenda, PedidoItem, Produto
from app.pedidos import agora

bp = Blueprint('combos', __name__, url_prefix='/combos')


# ---------------------------------------------------------------- regra

def combos_validos(onde):
    """Combos que valem hoje no 'pdv' ou na 'loja'."""
    hoje = agora().date()
    q = Combo.query.filter_by(ativo=True)
    q = q.filter_by(no_pdv=True) if onde == 'pdv' else q.filter_by(na_loja=True)
    return [c for c in q.order_by(Combo.id).all() if c.valido(hoje)]


_PRECO_NO_NOME = re.compile(r'[\s\-–—:|·]*\(?\b\d+\s*(un\.?|unid\.?)?\s*(por|x)\s*(r\$)?\s*\d+([.,]\d{1,2})?\s*(r\$|reais)?\)?\s*$',
                            re.I)


def rotulo_curto(nome):
    """'Trufas LaCreme 13g 4 por 12 R$' -> 'Trufas LaCreme 13g' (a oferta já aparece em destaque ao lado)."""
    curto = _PRECO_NO_NOME.sub('', nome or '').strip(' -–—:|·')
    return curto or nome


def tem_estoque(c, disponivel):
    """Dá para montar pelo menos 1 combo? disponivel(produto) = unidades que podem ser vendidas."""
    return sum(max(disponivel(p), 0) for p in c.produtos) >= c.quantidade


def combo_dict(c, so_produtos=None):
    ids = [p.id for p in c.produtos if so_produtos is None or p.id in so_produtos]
    return {'id': c.id, 'nome': c.nome, 'rotulo': rotulo_curto(c.nome), 'quantidade': c.quantidade,
            'preco': round(c.preco, 2), 'produtos': ids, 'titulo': c.titulo, 'promocao': c.promocao}


def _distribuir(pegar, preco, n):
    """[(pid, qtd)] -> [(pid, qtd, preço unitário)] somando exatamente `preco`."""
    centavos = round(preco * 100)
    base, sobra = divmod(centavos, n)
    linhas, i = [], 0
    for pid, k in pegar:
        for _ in range(k):
            unit = (base + (1 if i >= n - sobra else 0)) / 100
            if linhas and linhas[-1][0] == pid and linhas[-1][2] == unit:
                linhas[-1][1] += 1
            else:
                linhas.append([pid, 1, unit])
            i += 1
    return [tuple(l) for l in linhas]


def aplicar(itens, combos):
    """itens: [(produto_id, qtd, preço de tabela)] — só unidades que podem entrar em combo.
    combos: [combo_dict]. Devolve (grupos, resto):
      grupos = [{'combo': dict, 'linhas': [(pid, qtd, preço)], 'tabela': soma a preço cheio, 'economia': x}]
      resto  = {pid: qtd que ficou fora de combo}"""
    resto, preco = {}, {}
    for pid, q, p in itens:
        if q > 0:
            resto[pid] = resto.get(pid, 0) + q
            preco[pid] = p
    grupos = []
    for c in sorted(combos, key=lambda c: (round(c['preco'] * 100) / c['quantidade'], c['id'])):
        n = c['quantidade']
        if n < 1:
            continue
        eleg = sorted((pid for pid in set(c['produtos']) if resto.get(pid)), key=lambda pid: (-preco[pid], pid))
        while sum(resto[pid] for pid in eleg) >= n:
            pegar, falta = [], n
            for pid in eleg:
                k = min(resto[pid], falta)
                if k:
                    pegar.append((pid, k))
                    falta -= k
                if not falta:
                    break
            tabela = round(sum(preco[pid] * k for pid, k in pegar), 2)
            if tabela <= c['preco'] + 0.004:
                break
            for pid, k in pegar:
                resto[pid] -= k
            eleg = [pid for pid in eleg if resto[pid]]
            grupos.append({'combo': c, 'linhas': _distribuir(pegar, c['preco'], n), 'tabela': tabela,
                           'economia': round(tabela - c['preco'], 2)})
    return grupos, {pid: q for pid, q in resto.items() if q}


def conferir_grupos(linhas, onde, extras=()):
    """Confere os combos que vieram prontos do PDV. linhas: [(produto, qtd, preço, combo_id, grupo)].
    extras: ids de combos da loja que também valem (entrega de pedido feito na loja).
    Levanta ValueError com a explicação se algum combo não fecha."""
    validos = {c.id: c for c in combos_validos(onde)}
    if extras:
        validos.update({c.id: c for c in combos_validos('loja') if c.id in extras})
    grupos = {}
    for prod, q, preco, combo_id, grupo in linhas:
        if combo_id is None:
            continue
        grupos.setdefault(grupo, {'combo_id': combo_id, 'linhas': []})
        if grupos[grupo]['combo_id'] != combo_id:
            raise ValueError('combo misturado no carrinho; recarregue a página')
        grupos[grupo]['linhas'].append((prod, q, preco))
    for g in grupos.values():
        c = validos.get(g['combo_id'])
        if c is None:
            raise ValueError('um combo do carrinho não vale mais (desativado ou fora da validade); recarregue a página')
        ids = {p.id for p in c.produtos}
        if any(prod.id not in ids for prod, _, _ in g['linhas']):
            raise ValueError(f'produto fora do combo {c.nome}')
        if sum(q for _, q, _ in g['linhas']) != c.quantidade:
            raise ValueError(f'o combo {c.nome} precisa de {c.quantidade} unidades')
        if abs(sum(q * p for _, q, p in g['linhas']) - c.preco) > 0.011:
            raise ValueError(f'o preço do combo {c.nome} não confere')


def agrupar(itens):
    """Itens de venda/pedido -> blocos para mostrar: ('combo', combo, [itens], total) ou ('item', item)."""
    blocos, por_grupo = [], {}
    for it in itens:
        if it.combo_id and it.combo_grupo:
            chave = (it.combo_id, it.combo_grupo)
            if chave not in por_grupo:
                por_grupo[chave] = ['combo', it.combo, [], 0.0]
                blocos.append(por_grupo[chave])
            por_grupo[chave][2].append(it)
            por_grupo[chave][3] = round(por_grupo[chave][3] + it.quantidade * it.preco_unitario, 2)
        else:
            blocos.append(['item', it])
    return [tuple(b) for b in blocos]


# ---------------------------------------------------------------- cadastro (com login)

def _dados_do_form(combo):
    nome = ' '.join((request.form.get('nome') or '').split())[:80]
    try:
        n = int(request.form.get('quantidade') or 0)
        texto = (request.form.get('preco') or '0').replace('R$', '').strip()
        if ',' in texto:                                   # "1.234,50" -> 1234.50
            texto = texto.replace('.', '').replace(',', '.')
        preco = round(float(texto), 2)
    except ValueError:
        raise ValueError('Quantidade ou preço inválido.')
    datas = []
    for campo in ('inicio', 'fim'):
        v = request.form.get(campo) or ''
        try:
            datas.append(datetime.strptime(v, '%Y-%m-%d').date() if v else None)
        except ValueError:
            raise ValueError('Data inválida.')
    ids = {int(i) for i in request.form.getlist('produtos') if i.isdigit()}
    produtos = Produto.query.filter(Produto.id.in_(ids)).all() if ids else []
    if not nome:
        raise ValueError('Dê um nome (ex.: Trufas laCreme 4 por 12, ou Panettone Frutas em promoção).')
    if not 1 <= n <= 50:
        raise ValueError('Informe de 1 a 50 unidades (1 = preço promocional).')
    if preco <= 0:
        raise ValueError('Informe o preço do combo.')
    if not produtos:
        raise ValueError('Marque os produtos que o cliente pode escolher.')
    if datas[0] and datas[1] and datas[1] < datas[0]:
        raise ValueError('O fim da validade é antes do início.')
    combo.nome, combo.quantidade, combo.preco = nome, n, preco
    combo.inicio, combo.fim = datas
    combo.ativo = request.form.get('ativo') == '1'
    combo.no_pdv = request.form.get('no_pdv') == '1'
    combo.na_loja = request.form.get('na_loja') == '1'
    combo.produtos = produtos
    if not (combo.no_pdv or combo.na_loja):
        raise ValueError('Marque onde o combo vale: PDV, loja online ou os dois.')


@bp.route('/')
def lista():
    hoje = agora().date()
    combos = Combo.query.order_by(Combo.ativo.desc(), Combo.nome).all()
    estoque = {c.id: sum(max(p.quantidade or 0, 0) for p in c.produtos) for c in combos}
    usos = dict(db.session.query(ItemVenda.combo_id, db.func.count(db.distinct(ItemVenda.venda_id)))
                .filter(ItemVenda.combo_id.isnot(None)).group_by(ItemVenda.combo_id).all())
    from app.models import Empresa
    regras_qtd = DescontoQuantidade.query.order_by(DescontoQuantidade.ativo.desc(), DescontoQuantidade.minimo_itens).all()
    return render_template('combos.html', combos=combos, hoje=hoje, usos=usos, estoque=estoque, empresa=Empresa.atual(),
                           regras_qtd=regras_qtd)


@bp.route('/black')
def black_tela():
    """Black Friday numa página própria (usada 1x por ano; na lista de promoções fica só uma faixa)."""
    from app import black
    from app.models import Empresa
    emp = Empresa.atual()
    try:
        margem = float((request.args.get('margem') or '').replace(',', '.'))
    except ValueError:
        margem = emp.black_margem if emp.black_margem is not None else black.MARGEM_PADRAO
    return render_template('black.html', empresa=emp, margem=margem, black=black.previa(margem))


@bp.route('/black', methods=['POST'])
def black_friday():
    from app import black
    acao = request.form.get('acao')
    if acao == 'desligar':
        n = black.desligar()
        db.session.commit()
        flash(f'Black Friday desligada: {n} produto(s) voltaram ao preço normal. A loja voltou ao tema normal.', 'success')
        return redirect(url_for('combos.black_tela'))
    try:
        margem = float((request.form.get('margem') or '').replace(',', '.'))
    except ValueError:
        margem = -1
    if not 0 <= margem <= 50:
        flash('Margem da Black: use um número entre 0 e 50 (%).', 'danger')
        return redirect(url_for('combos.black_tela'))
    escolhas, erros = {}, []
    for pid in request.form.getlist('ids'):
        if not pid.isdigit():
            continue
        prod = db.session.get(Produto, int(pid))
        if prod is None:
            continue
        if request.form.get(f'inc_{pid}') != '1':
            escolhas[prod.id] = False
            continue
        txt = (request.form.get(f'man_{pid}') or '').strip().replace('R$', '').replace(',', '.').strip()
        if not txt:
            escolhas[prod.id] = None
            continue
        try:
            valor = round(float(txt), 2)
        except ValueError:
            valor = -1
        normal = prod.preco_normal or prod.preco
        if not 0 < valor < normal:
            erros.append(f'{prod.nome} ({txt}: tem que ser maior que zero e menor que o normal, R$ {normal:.2f})')
        escolhas[prod.id] = valor
    if erros:
        flash('Preço manual inválido: ' + '; '.join(erros).replace('.', ','), 'danger')
        return redirect(url_for('combos.black_tela', margem=f'{margem:g}'))
    iscas = {int(pid) for pid in request.form.getlist('ids') if pid.isdigit() and request.form.get(f'isca_{pid}') == '1'}
    n = black.ligar(margem, escolhas, iscas)
    db.session.commit()
    flash(f'🖤 Black Friday ligada com {margem:g}% de margem: {n} produto(s) com preço Black no PDV e na loja. '
          'Lembre de pausar os outros combos/promoções.', 'success')
    return redirect(url_for('combos.black_tela'))


@bp.route('/novo', methods=['GET', 'POST'])
@bp.route('/<int:id>', methods=['GET', 'POST'])
def editar(id=None):
    combo = db.get_or_404(Combo, id) if id else Combo(ativo=True, no_pdv=True, na_loja=True,
                                                     quantidade=1 if request.args.get('tipo') == 'promocao' else None)
    if request.method == 'POST':
        try:
            with db.session.no_autoflush:
                _dados_do_form(combo)
        except ValueError as e:
            db.session.rollback()
            flash(str(e), 'danger')
            return render_template('combo_form.html', combo=combo, produtos=_produtos(), form=request.form)
        if combo.id is None:
            db.session.add(combo)
        db.session.commit()
        flash(f'{combo.tipo} "{combo.nome}" salvo: {combo.titulo}.', 'success')
        return redirect(url_for('combos.lista'))
    return render_template('combo_form.html', combo=combo, produtos=_produtos(), form=None)


def _produtos():
    return Produto.query.order_by(Produto.categoria, Produto.nome).all()


# ---------------------------------------------------------------- desconto por quantidade ("leve 5, ganhe 5%")

def _regra_do_form(regra):
    f = request.form
    nome = ' '.join((f.get('nome') or '').split())[:80]
    try:
        n = int(f.get('minimo_itens') or 0)
        pct = float((f.get('percentual') or '').replace('%', '').replace(',', '.').strip() or 0)
        inicio, fim = [datetime.strptime(f.get(c), '%Y-%m-%d').date() if f.get(c) else None for c in ('inicio', 'fim')]
    except ValueError:
        raise ValueError('Confira a quantidade, o percentual e as datas.')
    if not nome:
        raise ValueError('Dê um nome (ex.: Leve 5, ganhe 5%).')
    if not 2 <= n <= 100:
        raise ValueError('A quantidade mínima vai de 2 a 100 itens.')
    if not 0 < pct <= 50:
        raise ValueError('O desconto vai de 0,1% a 50%.')
    if inicio and fim and fim < inicio:
        raise ValueError('O fim da validade é antes do início.')
    regra.nome, regra.minimo_itens, regra.percentual = nome, n, round(pct, 2)
    regra.inicio, regra.fim = inicio, fim
    regra.ativo = f.get('ativo') == '1'
    regra.acumula = f.get('acumula') == '1'
    regra.com_cupom = f.get('com_cupom') == '1'
    regra.no_pdv, regra.na_loja = f.get('no_pdv') == '1', f.get('na_loja') == '1'
    if not (regra.no_pdv or regra.na_loja):
        raise ValueError('Marque onde vale: PDV, loja online ou os dois.')


@bp.route('/quantidade/novo', methods=['GET', 'POST'])
@bp.route('/quantidade/<int:id>', methods=['GET', 'POST'])
def editar_qtd(id=None):
    regra = db.get_or_404(DescontoQuantidade, id) if id else DescontoQuantidade(
        ativo=True, no_pdv=True, na_loja=True, acumula=True, com_cupom=True)
    if request.method == 'POST':
        try:
            _regra_do_form(regra)
        except ValueError as e:
            db.session.rollback()
            flash(str(e), 'danger')
            return render_template('desconto_qtd_form.html', regra=regra, form=request.form)
        if regra.id is None:
            db.session.add(regra)
        db.session.commit()
        flash(f'Desconto "{regra.nome}" salvo: {regra.titulo}.', 'success')
        return redirect(url_for('combos.lista'))
    return render_template('desconto_qtd_form.html', regra=regra, form=None)


@bp.route('/quantidade/<int:id>/ativo', methods=['POST'])
def alternar_qtd(id):
    regra = db.get_or_404(DescontoQuantidade, id)
    regra.ativo = not regra.ativo
    db.session.commit()
    flash(f'Desconto "{regra.nome}" {"ativado" if regra.ativo else "desativado"}.', 'success' if regra.ativo else 'info')
    return redirect(url_for('combos.lista'))


@bp.route('/quantidade/<int:id>/excluir', methods=['POST'])
def excluir_qtd(id):
    from app.models import Pedido, Venda
    regra = db.get_or_404(DescontoQuantidade, id)
    if Venda.query.filter_by(desconto_qtd_id=regra.id).first() or Pedido.query.filter_by(desconto_qtd_id=regra.id).first():
        regra.ativo = False
        flash(f'O desconto "{regra.nome}" já foi usado em vendas/pedidos: em vez de excluir, ele foi desativado.', 'info')
    else:
        db.session.delete(regra)
        flash(f'Desconto "{regra.nome}" excluído.', 'success')
    db.session.commit()
    return redirect(url_for('combos.lista'))


@bp.route('/<int:id>/ativo', methods=['POST'])
def alternar(id):
    combo = db.get_or_404(Combo, id)
    combo.ativo = not combo.ativo
    db.session.commit()
    flash(f'{combo.tipo} "{combo.nome}" {"ativado" if combo.ativo else "desativado"}.', 'success' if combo.ativo else 'info')
    return redirect(url_for('combos.lista'))


@bp.route('/<int:id>/excluir', methods=['POST'])
def excluir(id):
    combo = db.get_or_404(Combo, id)
    usado = (ItemVenda.query.filter_by(combo_id=combo.id).first() or PedidoItem.query.filter_by(combo_id=combo.id).first())
    if usado:
        combo.ativo = False
        db.session.commit()
        flash(f'O combo "{combo.nome}" já foi usado em vendas/pedidos: em vez de excluir, ele foi desativado '
              '(o histórico continua mostrando o combo).', 'info')
    else:
        db.session.delete(combo)
        db.session.commit()
        flash(f'{combo.tipo} "{combo.nome}" excluído.', 'success')
    return redirect(url_for('combos.lista'))
