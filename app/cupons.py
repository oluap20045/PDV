"""Cupons de desconto: valem no PDV e/ou na loja online.

Regra (uma só, usada pelo PDV e pela loja — o navegador só mostra o que o servidor calcula):
- o cupom precisa estar ativo, dentro da validade, ligado no lugar (PDV/loja) e com usos sobrando
  (no total e para o cliente);
- a compra mínima é conferida no total do carrinho (já com combos e promoções);
- sem "acumula": o desconto só incide nos itens a preço cheio — item em combo, em promoção, na Black Friday
  ou com preço mexido à mão fica de fora;
- percentual: % da base que entra no cupom; valor: R$ fixo, no máximo a base (nunca deixa item negativo);
- o desconto é repartido entre as unidades que entram, proporcional ao preço, em centavos exatos.
  Assim cada item guarda o preço que realmente saiu (margem e custo por item continuam certos).
"""
import re
from datetime import date, datetime

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from app import db
from app.models import Cliente, Cupom, CupomUso, Produto
from app.pedidos import agora

bp = Blueprint('cupons', __name__, url_prefix='/cupons')

RE_CODIGO = re.compile(r'^[A-Z0-9_-]{3,20}$')


class CupomInvalido(ValueError):
    pass


def normalizar(codigo):
    return re.sub(r'\s+', '', str(codigo or '')).upper()[:20]


def achar(codigo):
    codigo = normalizar(codigo)
    return Cupom.query.filter_by(codigo=codigo).first() if codigo else None


def usos_ativos(cupom, cliente_id=None, ignorar_pedido=None):
    q = CupomUso.query.filter_by(cupom_id=cupom.id, cancelado=False)
    if cliente_id is not None:
        q = q.filter_by(cliente_id=cliente_id)
    if ignorar_pedido is not None:            # entrega de pedido: o uso já foi contado no pedido
        q = q.filter(db.or_(CupomUso.pedido_id.is_(None), CupomUso.pedido_id != ignorar_pedido))
    return q.count()


def checar(cupom, onde, cliente=None, hoje=None):
    """Confere se o cupom pode ser usado agora. Levanta CupomInvalido com a mensagem para o cliente."""
    hoje = hoje or agora().date()
    if cupom is None or not cupom.ativo:
        raise CupomInvalido('Cupom não encontrado.')
    if onde == 'pdv' and not cupom.no_pdv:
        raise CupomInvalido('Este cupom vale só na loja online.')
    if onde == 'loja' and not cupom.na_loja:
        raise CupomInvalido('Este cupom não vale na loja online.')
    if cupom.inicio and hoje < cupom.inicio:
        raise CupomInvalido(f'Este cupom vale a partir de {cupom.inicio.strftime("%d/%m")}.')
    if cupom.fim and hoje > cupom.fim:
        raise CupomInvalido('Este cupom expirou.')
    if cupom.limite_total and usos_ativos(cupom) >= cupom.limite_total:
        raise CupomInvalido('Este cupom já esgotou.')
    if cupom.limite_cliente and cliente is not None:
        if cliente.padrao:
            raise CupomInvalido('Identifique o cliente para usar este cupom (limite por cliente).')
        if usos_ativos(cupom, cliente.id) >= cupom.limite_cliente:
            raise CupomInvalido('Você já usou este cupom.' if onde == 'loja' else 'Este cliente já usou este cupom.')


def elegivel(cupom, produto, preco, combo_id, preco_ref=None):
    """preco_ref: preço antes do desconto por quantidade (ele não conta como "promoção" para o cupom)."""
    if cupom.acumula:
        return preco > 0
    ref = preco if preco_ref is None else preco_ref
    em_promocao = (combo_id is not None or produto.preco_normal is not None or produto.black_isca
                   or abs(ref - produto.preco) > 0.004)
    return preco > 0 and not em_promocao


def calcular(cupom, linhas):
    """linhas: [{'produto', 'qtd', 'preco', 'combo_id', ...}]. Devolve o desconto em R$ (ou levanta CupomInvalido)."""
    subtotal = round(sum(l['qtd'] * l['preco'] for l in linhas), 2)
    if cupom.minimo and subtotal + 0.004 < cupom.minimo:
        rs = lambda v: f'R$ {v:.2f}'.replace('.', ',')
        raise CupomInvalido(f'Compra mínima de {rs(cupom.minimo)} para este cupom (faltam {rs(cupom.minimo - subtotal)}).')
    base = round(sum(l['qtd'] * l['preco'] for l in linhas if elegivel(cupom, l['produto'], l['preco'], l.get('combo_id'), l.get('preco_ref'))), 2)
    if base <= 0:
        raise CupomInvalido('Os itens do carrinho já estão em promoção/combo: este cupom não acumula.')
    if cupom.tipo == 'valor':
        desconto = min(cupom.valor, base)
    else:
        desconto = base * min(max(cupom.valor, 0), 100) / 100
    return round(desconto, 2)


def distribuir(cupom, linhas, desconto, pode=None):
    """Reparte o desconto nas unidades que entram no cupom (proporcional ao preço, centavos exatos).
    pode(linha): quem entra (padrão: as linhas elegíveis ao cupom; o desconto por quantidade usa o dele).
    Devolve novas linhas (mesmas chaves); uma linha pode virar duas quando os centavos não dividem igual."""
    unidades = []          # (índice da linha, preço em centavos)
    if pode is None:
        pode = lambda l: elegivel(cupom, l['produto'], l['preco'], l.get('combo_id'), l.get('preco_ref'))
    for i, l in enumerate(linhas):
        if pode(l):
            unidades += [(i, round(l['preco'] * 100))] * l['qtd']
    alvo = round(desconto * 100)
    base = sum(c for _, c in unidades)
    if not unidades or alvo <= 0 or base <= 0:
        return [dict(l) for l in linhas]
    alvo = min(alvo, base)
    parte = [c * alvo // base for _, c in unidades]
    resto = alvo - sum(parte)
    # centavos que sobraram: um para cada unidade, das mais caras primeiro, sem passar do preço
    for k in sorted(range(len(unidades)), key=lambda k: -unidades[k][1]):
        if resto <= 0:
            break
        if parte[k] < unidades[k][1]:
            parte[k] += 1
            resto -= 1
    novos = {}             # índice da linha -> {preço final em centavos: qtd}
    for (i, c), d in zip(unidades, parte):
        novos.setdefault(i, {})
        novos[i][c - d] = novos[i].get(c - d, 0) + 1
    saida = []
    for i, l in enumerate(linhas):
        if i not in novos:
            saida.append(dict(l))
            continue
        for centavos, q in sorted(novos[i].items(), reverse=True):
            saida.append(dict(l, qtd=q, preco=centavos / 100))
    return saida


def registrar_uso(cupom, desconto, cliente_id=None, pedido_id=None, venda_id=None):
    db.session.add(CupomUso(cupom_id=cupom.id, desconto=desconto, cliente_id=cliente_id, pedido_id=pedido_id,
                            venda_id=venda_id, data=agora()))


def cancelar_uso_do_pedido(pedido, cancelado=True):
    for u in CupomUso.query.filter_by(pedido_id=pedido.id).all():
        u.cancelado = cancelado


def resposta(cupom, desconto):
    return {'ok': True, 'codigo': cupom.codigo, 'desconto': desconto, 'titulo': cupom.titulo,
            'acumula': cupom.acumula}


# ---------------------------------------------------------------- PDV: conferir o cupom com o carrinho

def linhas_do_pdv(carrinho):
    """carrinho[] do PDV ('produto|qtd|preço[|combo|grupo]') -> linhas."""
    linhas = []
    for item in carrinho:
        partes = item.split('|')
        produto = db.session.get(Produto, int(partes[0]))
        if produto is None:
            raise CupomInvalido('Produto não encontrado.')
        q = int(partes[1])
        preco = round(float(partes[2]), 2) if len(partes) > 2 and partes[2] else produto.preco
        combo_id = int(partes[3]) if len(partes) > 4 and partes[3] else None
        grupo = int(partes[4]) if combo_id else None
        linhas.append({'produto': produto, 'qtd': q, 'preco': preco, 'combo_id': combo_id, 'grupo': grupo})
    return linhas


@bp.route('/conferir', methods=['POST'])
def conferir():
    """Usado pelo PDV a cada mudança do carrinho: devolve o desconto que o cupom dá agora."""
    dados = request.get_json(silent=True) or {}
    cupom = achar(dados.get('codigo'))
    cliente = db.session.get(Cliente, int(dados.get('cliente_id') or 0))
    try:
        checar(cupom, 'pdv', cliente)
        linhas = linhas_do_pdv(dados.get('carrinho') or [])
        if not linhas:
            raise CupomInvalido('Carrinho vazio.')
        from app import desconto_qtd
        linhas, _, _ = desconto_qtd.aplicar(linhas, 'pdv', tem_cupom=True)   # o cupom vem depois do "leve N"
        return jsonify(resposta(cupom, calcular(cupom, linhas)))
    except CupomInvalido as e:
        return jsonify(ok=False, erro=str(e)), 200
    except (TypeError, ValueError):
        return jsonify(ok=False, erro='Carrinho inválido.'), 400


# ---------------------------------------------------------------- cadastro

def _numero(txt):
    txt = (txt or '').strip().replace('R$', '').replace('%', '').strip()
    if ',' in txt:
        txt = txt.replace('.', '').replace(',', '.')
    return float(txt) if txt else None


def _data(txt):
    return datetime.strptime(txt, '%Y-%m-%d').date() if txt else None


def _dados_do_form(cupom):
    f = request.form
    codigo = normalizar(f.get('codigo'))
    if not RE_CODIGO.match(codigo):
        raise ValueError('Código: de 3 a 20 letras/números (pode usar - e _), sem espaço. Ex.: NATAL10')
    outro = Cupom.query.filter(Cupom.codigo == codigo, Cupom.id != (cupom.id or 0)).first()
    if outro:
        raise ValueError(f'Já existe o cupom {codigo}.')
    tipo = f.get('tipo')
    if tipo not in ('percentual', 'valor'):
        raise ValueError('Escolha o tipo de desconto.')
    try:
        valor = _numero(f.get('valor'))
        minimo = _numero(f.get('minimo')) or 0.0
        inicio, fim = _data(f.get('inicio')), _data(f.get('fim'))
        limite_total = int(f['limite_total']) if (f.get('limite_total') or '').strip() else None
        limite_cliente = int(f['limite_cliente']) if (f.get('limite_cliente') or '').strip() else None
    except ValueError:
        raise ValueError('Confira os números e as datas.')
    if valor is None or valor <= 0 or (tipo == 'percentual' and valor > 100):
        raise ValueError('Desconto inválido: em % vai de 1 a 100; em R$, maior que zero.')
    if minimo < 0 or (limite_total is not None and limite_total < 1) or (limite_cliente is not None and limite_cliente < 1):
        raise ValueError('Compra mínima e limites não podem ser negativos (deixe em branco para "sem limite").')
    if inicio and fim and fim < inicio:
        raise ValueError('A validade termina antes de começar.')
    no_pdv, na_loja = bool(f.get('no_pdv')), bool(f.get('na_loja'))
    if not (no_pdv or na_loja):
        raise ValueError('Marque onde o cupom vale: PDV, loja ou os dois.')
    cupom.codigo, cupom.tipo, cupom.valor, cupom.minimo = codigo, tipo, round(valor, 2), round(minimo, 2)
    cupom.descricao = (f.get('descricao') or '').strip()[:120] or None
    cupom.inicio, cupom.fim = inicio, fim
    cupom.limite_total, cupom.limite_cliente = limite_total, limite_cliente
    cupom.no_pdv, cupom.na_loja, cupom.acumula = no_pdv, na_loja, bool(f.get('acumula'))
    cupom.ativo = bool(f.get('ativo'))


@bp.route('/')
def lista():
    cupons = Cupom.query.order_by(Cupom.ativo.desc(), Cupom.criado_em.desc()).all()
    stats = {}
    for c in cupons:
        usos = CupomUso.query.filter_by(cupom_id=c.id, cancelado=False)
        stats[c.id] = {'usos': usos.count(),
                       'desconto': round(sum(u.desconto for u in usos), 2)}
    return render_template('cupons.html', cupons=cupons, stats=stats, hoje=agora().date())


@bp.route('/novo', methods=['GET', 'POST'])
@bp.route('/<int:id>', methods=['GET', 'POST'])
def editar(id=None):
    cupom = db.get_or_404(Cupom, id) if id else Cupom(ativo=True, no_pdv=True, na_loja=True, acumula=False,
                                                      limite_cliente=1, tipo='percentual', minimo=0)
    if request.method == 'POST':
        try:
            _dados_do_form(cupom)
        except ValueError as e:
            flash(str(e), 'danger')
            return render_template('cupom_form.html', cupom=cupom, form=request.form, usos=[])
        if cupom.id is None:
            db.session.add(cupom)
        db.session.commit()
        flash(f'Cupom {cupom.codigo} salvo: {cupom.titulo}.', 'success')
        return redirect(url_for('cupons.lista'))
    usos = (CupomUso.query.filter_by(cupom_id=cupom.id).order_by(CupomUso.data.desc()).limit(100).all()
            if cupom.id else [])
    return render_template('cupom_form.html', cupom=cupom, form=None, usos=usos)


@bp.route('/<int:id>/ativo', methods=['POST'])
def alternar(id):
    cupom = db.get_or_404(Cupom, id)
    cupom.ativo = not cupom.ativo
    db.session.commit()
    flash(f'Cupom {cupom.codigo} {"ligado" if cupom.ativo else "desligado"}.', 'info')
    return redirect(url_for('cupons.lista'))
