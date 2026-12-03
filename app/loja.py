"""Loja online do condomínio.

`bp` (/loja/...) é PÚBLICO: catálogo, carrinho, pedido e a página do pedido do cliente.
`bp_admin` (/loja-admin/...) exige login como o resto do sistema: configuração, fotos e o que aparece.

O pedido da loja é um Pedido normal (origem='loja'): reserva estoque, aparece em Pedidos
e é entregue/cobrado pelo PDV como qualquer outro.
"""
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, url_for

from app import db
from app.models import (Cliente, Cupom, Empresa, ItemVenda, LojaEvento, Pedido, PedidoItem, Produto, ProdutoFoto,
                        TIPOS_EVENTO, Venda)
from app.pedidos import agora, alocar
from app import pix
from app.combos import agrupar, aplicar as aplicar_combos, combo_dict, combos_validos

bp = Blueprint('loja', __name__, url_prefix='/loja')
bp_admin = Blueprint('loja_admin', __name__, url_prefix='/loja-admin')

PAGAMENTOS = ['Pix', 'Dinheiro', 'Cartão']          # sempre na entrega (o pedido guarda 'Pix na entrega' etc.)
# endereço do condomínio digitado num campo só: "Bloco 3, ap 42", "bl 3 apto 42", "3/42"
# bloco e apto precisam de algo entre eles (espaço, vírgula, 'ap'...): '268' sozinho é ambíguo (2/68? 26/8?)
RE_BLOCO_APTO = re.compile(r'^\s*(?:bloco|bl|b)?\.?\s*([0-9]{1,2}[a-z]?|[a-z])'
                           r'(?:\s*[,/\-]?\s*(?:apartamento|apto|apt|ap)\.?\s*|\s*[,/\-]\s*|\s+|(?<=[a-z]))'
                           r'([0-9]{1,4}[a-z]?)\s*$', re.I)
STATUS_CLIENTE = {'aberto': 'Recebido — em preparação', 'entregue': 'Entregue', 'cancelado': 'Cancelado'}
MAX_POR_ITEM = 30
MAX_ITENS = 40
FOTO_MAX = 1_500_000
MIMES_FOTO = {b'\xff\xd8\xff': 'image/jpeg', b'\x89PNG': 'image/png', b'RIFF': 'image/webp'}

# limite simples por IP (por processo do gunicorn): evita alguém encher a lista de pedidos
_tentativas = defaultdict(deque)
LIMITE_PEDIDOS, JANELA = 6, 600


def _ip():
    return request.headers.get('CF-Connecting-IP') or request.headers.get('X-Forwarded-For', '').split(',')[0].strip() \
        or request.remote_addr or '?'


def _excedeu_limite():
    fila, agora_s = _tentativas[_ip()], time.monotonic()
    while fila and agora_s - fila[0] > JANELA:
        fila.popleft()
    if len(fila) >= LIMITE_PEDIDOS:
        return True
    fila.append(agora_s)
    return False


def estoque_livre():
    """Estoque de cada produto descontando o que já está reservado para pedidos em aberto."""
    pedidos, situacao = alocar()
    reservado = defaultdict(int)
    for ped in pedidos:
        for it in ped.itens:
            reservado[it.produto_id] += situacao[it.id][0]
    return lambda prod: max((prod.quantidade or 0) - reservado.get(prod.id, 0), 0)


MINUSCULAS = {'de', 'da', 'do', 'das', 'dos', 'ao', 'com', 'e', 'em', 'a', 'o'}
SIGLAS = {'CX': 'Cx', 'UN': 'un', 'G': 'g', 'KG': 'kg', 'ML': 'ml'}


def nome_vitrine(nome):
    """Só para exibir na loja: 'CX 70 MIAU RECHEADO 30G' -> 'Cx 70 Miau Recheado 30 g'; tira '(1002642)' do fim."""
    n = re.sub(r'\s*\(\d{4,}\)\s*$', '', nome or '').strip()
    if not re.search(r'[a-zà-ú]', n):                       # tudo em maiúsculas
        palavras = n.lower().split()
        n = ' '.join(w if i and w in MINUSCULAS else SIGLAS.get(w.upper(), w[:1].upper() + w[1:])
                     for i, w in enumerate(palavras))
    return re.sub(r'(\d)\s*(g|kg|ml)\b', r'\1 \2', n, flags=re.I)


def eh_isca(p):
    """Black Friday: produto "isca" (ex.: R$ 0,01) — 1 por pedido e só com outro produto no carrinho."""
    return bool(p.black_isca and p.preco_normal)


def preco_no_carrinho(p, tem_outro):
    """Preço de tabela que vale no pedido: a isca sozinha (sem outro produto que não seja isca) sai pelo preço normal."""
    return round(p.preco_normal if eh_isca(p) and not tem_outro else p.preco, 2)


DIAS_MAIS_PEDIDOS = 45
TOP_MAIS_PEDIDOS = 4


def mais_vendidos(dias=DIAS_MAIS_PEDIDOS):
    """{produto_id: unidades} vendidas nos últimos `dias` (PDV + loja) + o que está em pedido aberto da loja."""
    desde = agora() - timedelta(days=dias)
    vendas = (db.session.query(ItemVenda.produto_id, db.func.sum(ItemVenda.quantidade))
              .join(Venda, Venda.id == ItemVenda.venda_id).filter(Venda.data >= desde)
              .group_by(ItemVenda.produto_id).all())
    total = {pid: int(q or 0) for pid, q in vendas}
    abertos = (db.session.query(PedidoItem.produto_id, db.func.sum(PedidoItem.quantidade))
               .join(Pedido, Pedido.id == PedidoItem.pedido_id)
               .filter(Pedido.status == 'aberto', Pedido.criado_em >= desde).group_by(PedidoItem.produto_id).all())
    for pid, q in abertos:
        total[pid] = total.get(pid, 0) + int(q or 0)
    return total


def _vitrine():
    livre = estoque_livre()
    vendidos = mais_vendidos()
    produtos = (Produto.query.filter_by(na_loja=True).options(db.selectinload(Produto.foto))   # fotos numa consulta só
                .order_by(Produto.categoria, Produto.nome).all())
    itens = []
    for n, p in enumerate(produtos):
        disp = livre(p)
        if disp > 0 and p.preco > 0:
            isca = eh_isca(p)
            itens.append({'id': p.id, 'nome': nome_vitrine(p.nome), 'preco': round(p.preco, 2),
                          'max': min(disp, 1 if isca else MAX_POR_ITEM), 'isca': isca,
                          'categoria': (p.categoria or 'Outros').strip() or 'Outros', 'descricao': p.descricao or '',
                          'foto': url_for('loja.foto', id=p.id, v=p.foto.versao) if p.foto else None,
                          # Black Friday: preço de tabela guardado = "de R$ X por R$ Y" e o % de desconto
                          'de': round(p.preco_normal, 2) if p.preco_normal and p.preco_normal > p.preco + 0.004 else None,
                          'vendidos': vendidos.get(p.id, 0), 'ordem_cat': n})
    # ordem padrão = mais pedidos primeiro; sem venda ainda: com foto antes, depois chocolate antes de "Outros"
    itens.sort(key=lambda i: (-i['vendidos'], i['foto'] is None, i['categoria'] == 'Outros', -i['preco']))
    top = [i for i in itens if i['vendidos'] >= 2][:TOP_MAIS_PEDIDOS]
    poucos = 0
    for i in itens:
        i['top'] = i in top
        # escassez só onde é verdade e ajuda: produto que sai bem e está acabando; no máximo 4 (selo demais vira ruído)
        i['poucos'] = i['max'] <= 2 and i['vendidos'] >= 2 and not i['isca'] and poucos < 4
        poucos += i['poucos']
    return itens


def fotos_topo(itens, n=3):
    """Fotos do topo: os mais pedidos, mas de categorias e linhas diferentes (nada de dois Bless lado a lado)."""
    familia = lambda i: re.sub(r'[^a-z]', '', (i['nome'].split() or [''])[0].lower())
    escolhidos, cats, fams = [], set(), set()
    com_foto = [i for i in itens if i['foto']]
    for exigir_categoria in (True, False):            # 1ª passada: categoria diferente; 2ª: só linha diferente
        for i in com_foto:
            if len(escolhidos) == n:
                break
            if i in escolhidos or familia(i) in fams or (exigir_categoria and i['categoria'] in cats):
                continue
            escolhidos.append(i)
            cats.add(i['categoria'])
            fams.add(familia(i))
    return [i['foto'] for i in escolhidos]


def prova_social(dias=30):
    """Quantos clientes diferentes (identificados) compraram nos últimos `dias`: '23 vizinhos compraram'."""
    desde = agora() - timedelta(days=dias)
    clientes = {cid for (cid,) in db.session.query(Venda.cliente_id).join(Cliente, Cliente.id == Venda.cliente_id)
                .filter(Venda.data >= desde, Cliente.padrao.is_(False)).distinct()}
    clientes |= {cid for (cid,) in db.session.query(Pedido.cliente_id)
                 .filter(Pedido.origem == 'loja', Pedido.status != 'cancelado', Pedido.criado_em >= desde).distinct()}
    return len(clientes)


def presentes_natal(itens, hoje=None):
    """De 15/11 a 24/12: faixas de preço para presente ('até R$ 30'), só as que têm produto."""
    hoje = hoje or agora().date()
    if not (date(hoje.year, 11, 15) <= hoje <= date(hoje.year, 12, 24)):
        return []
    faixas = []
    for limite in (20, 30, 50, 100):
        n = sum(1 for i in itens if (i.get('promo') or i['preco']) <= limite)
        if n and (not faixas or n > faixas[-1]['n']):
            faixas.append({'ate': limite, 'n': n})
    return faixas


def agendamento(emp, agora_=None):
    """Loja no automático e fora do horário: em vez de 'fechada', aceita pedido agendado para a próxima entrega
    (se ela for em até 2 dias). Devolve o datetime da próxima abertura ou None."""
    if emp.loja_modo != 'auto':
        return None
    aberta, proxima = emp.loja_situacao(agora_)
    if aberta or proxima is None or proxima - (agora_ or agora()) > timedelta(days=2):
        return None
    return proxima


def entrega_texto(emp, proxima=None):
    """'hoje entre 18:00 e 23:00' / 'amanhã às 18:00' — quando o pedido feito agora chega."""
    if proxima is not None:
        return _quando(proxima)
    momento = agora()
    j = emp.janela_em(momento) or emp.janela_do_dia(momento.date())
    if j and j[1] > momento:
        if j[0] <= momento:
            return f'hoje, até as {j[1].strftime("%H:%M")}'
        return f'hoje entre {j[0].strftime("%H:%M")} e {j[1].strftime("%H:%M")}'
    for d in range(1, 8):
        j = emp.janela_do_dia(momento.date() + timedelta(days=d))
        if j:
            return _quando(j[0])
    return None


def _whatsapp_loja(emp):
    d = re.sub(r'\D', '', emp.loja_whatsapp or emp.telefone or '')
    if len(d) in (10, 11):
        d = '55' + d
    return d if len(d) in (12, 13) else None


DIAS_SEMANA = ['seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom']
DIAS_NOMES = ['segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo']


def _quando(momento):
    """'hoje às 18:00', 'amanhã às 18:00', 'sáb. às 18:00'"""
    if momento is None:
        return None
    dias = (momento.date() - agora().date()).days
    dia = 'hoje' if dias == 0 else 'amanhã' if dias == 1 else DIAS_SEMANA[momento.weekday()] + '.'
    return f'{dia} às {momento.strftime("%H:%M")}'


def _pix_ok(emp):
    return bool(emp.pix_chave and emp.pix_nome and emp.pix_cidade)


@bp.after_request
def _cabecalhos(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    return resp


@bp.context_processor
def _sorteio_aberto():
    """Chamada para o sorteio aberto no topo da loja (e da loja fechada: o sorteio não depende do horário)."""
    from app.sorteios import quando, sorteio_em_destaque
    s = sorteio_em_destaque()
    return {'sorteio_aberto': s, 'sorteio_fim': quando(s.fim) if s else None}


# ---------------------------------------------------------------- público

@bp.route('/')
def index():
    emp = Empresa.atual()
    aberta, proxima = emp.loja_situacao()
    agendado = agendamento(emp)
    if not aberta and agendado is None:
        return render_template('loja/fechada.html', empresa=emp, proxima=_quando(proxima)), 503
    itens = _vitrine()
    categorias = list(dict.fromkeys(i['categoria'] for i in sorted(itens, key=lambda i: i['ordem_cat'])))
    categorias.sort(key=lambda c: c == 'Outros')          # "Outros" sempre por último
    pagamentos = PAGAMENTOS
    na_vitrine = {i['id'] for i in itens}
    por_id = {i['id']: i for i in itens}
    # só mostra o combo se o estoque livre (já descontadas as reservas) der para fechar pelo menos 1
    combos = [d for d in (combo_dict(c, na_vitrine) for c in combos_validos('loja'))
              if sum(por_id[pid]['max'] for pid in d['produtos']) >= d['quantidade']]
    for c in combos:
        opcoes = sorted((por_id[pid] for pid in c['produtos']), key=lambda i: -i['preco'])
        c['rotulo'] = nome_vitrine(c['rotulo'])
        c['fotos'] = [i['foto'] for i in opcoes if i['foto']][:3]
        c['cada'] = round(c['preco'] / c['quantidade'], 2)
        # "economize até": levando as opções mais caras (o cálculo real vem no carrinho)
        c['economia_max'] = round(opcoes[0]['preco'] * c['quantidade'] - c['preco'], 2) if opcoes else 0
        c['de'] = opcoes[0]['preco'] if opcoes else 0                     # preço promocional: "de R$ X por R$ Y"
        c['de_min'] = opcoes[-1]['preco'] if opcoes else 0
        c['pct'] = round(100 * (1 - c['preco'] / c['de'])) if c['de'] else 0
        c['max'] = sum(por_id[pid]['max'] for pid in c['produtos'])
    if emp.black_ativo:                       # na Black, combo que não sai mais barato que o preço Black some da vitrine
        combos = [c for c in combos if c['economia_max'] > 0.004]
    combos.sort(key=lambda c: not c['promocao'])                           # promoções primeiro
    for i in itens:
        i['combos'] = [c['id'] for c in combos if i['id'] in c['produtos']]
        promo = [c['preco'] for c in combos if c['promocao'] and i['id'] in c['produtos'] and c['preco'] < i['preco'] - 0.004]
        i['promo'] = min(promo) if promo else None
    from app import desconto_qtd
    regras_qtd = [desconto_qtd.regra_dict(r) for r in desconto_qtd.validas('loja')]
    vizinhos = prova_social()
    return render_template('loja/index.html', empresa=emp, itens=itens, categorias=categorias, pagamentos=pagamentos,
                           combos=combos, regras_qtd=regras_qtd, presentes=presentes_natal(itens),
                           fotos_topo=fotos_topo(itens),
                           vizinhos=vizinhos if vizinhos >= 5 else 0,
                           agendado=_quando(agendado) if agendado else None,
                           entrega=entrega_texto(emp, agendado))


@bp.route('/foto/<int:id>')
def foto(id):
    f = db.session.get(ProdutoFoto, id)
    if f is None:
        abort(404)
    return Response(f.dados, mimetype=f.mime, headers={'Cache-Control': 'public, max-age=31536000, immutable'})


@bp.route('/pedido', methods=['POST'])
def fazer_pedido():
    emp = Empresa.atual()
    aberta, proxima = emp.loja_situacao()
    agendado = agendamento(emp)
    if not aberta and agendado is None:
        msg = 'A loja acabou de fechar.' + (f' Abrimos {_quando(proxima)}.' if proxima else '')
        return jsonify(erro=msg), 503
    dados = request.get_json(silent=True) or {}
    if dados.get('site'):                       # campo isca: só robô preenche
        return jsonify(erro='Pedido recusado.'), 400
    if _excedeu_limite():
        return jsonify(erro='Muitos pedidos seguidos deste aparelho. Espere alguns minutos ou chame no WhatsApp.'), 429

    nome = re.sub(r'\s+', ' ', str(dados.get('nome') or '')).strip()[:150]
    whats = re.sub(r'\D', '', str(dados.get('whatsapp') or ''))
    if whats.startswith('55') and len(whats) in (12, 13):
        whats = whats[2:]
    from app.sorteios import achar_ou_criar_cliente, chave_nome, limpar_apto, limpar_bloco
    endereco = re.sub(r'\s+', ' ', str(dados.get('endereco') or dados.get('entrega') or '')).strip()[:120]
    if not endereco and dados.get('bloco') and dados.get('apartamento'):        # página antiga aberta no celular
        endereco = f"Bloco {dados['bloco']}, ap {dados['apartamento']}"
    m = RE_BLOCO_APTO.match(endereco)
    bloco, apto = (limpar_bloco(m.group(1)), limpar_apto(m.group(2))) if m else ('', '')
    entrega = f'Bloco {bloco}, apto {apto}' if bloco and apto else endereco
    pagamento = str(dados.get('pagamento') or '').replace(' na entrega', '')
    if len(nome) < 2:
        return jsonify(erro='Informe seu nome.'), 400
    if whats and len(whats) not in (10, 11):
        return jsonify(erro='Confira o celular: DDD + número (ou deixe em branco).'), 400
    if len(endereco) < 3:
        return jsonify(erro='Informe o endereço de entrega.'), 400
    if pagamento not in PAGAMENTOS:
        return jsonify(erro='Escolha a forma de pagamento.'), 400
    pagamento += ' na entrega'

    pedidos_itens = {}
    for it in (dados.get('itens') or [])[:MAX_ITENS]:
        try:
            pid, q = int(it.get('id')), int(it.get('qtd'))
        except (TypeError, ValueError, AttributeError):
            return jsonify(erro='Carrinho inválido. Recarregue a página.'), 400
        if q > 0:
            pedidos_itens[pid] = pedidos_itens.get(pid, 0) + q
    if not pedidos_itens:
        return jsonify(erro='Seu carrinho está vazio.'), 400

    # trava as linhas dos produtos: dois pedidos ao mesmo tempo não vendem a mesma unidade
    produtos = {p.id: p for p in Produto.query.filter(Produto.id.in_(pedidos_itens)).with_for_update().all()}
    livre = estoque_livre()
    faltou = []
    for pid, q in pedidos_itens.items():
        p = produtos.get(pid)
        if p is None or not p.na_loja or p.preco <= 0:
            faltou.append({'id': pid, 'nome': 'Produto indisponível', 'disponivel': 0})
        elif q > min(livre(p), 1 if eh_isca(p) else MAX_POR_ITEM):
            faltou.append({'id': pid, 'nome': p.nome, 'disponivel': min(livre(p), 1 if eh_isca(p) else MAX_POR_ITEM)})
    if faltou:
        db.session.rollback()
        nomes = ', '.join(f"{f['nome']} (tem {f['disponivel']})" for f in faltou)
        return jsonify(erro=f'Alguns itens acabaram de ser vendidos: {nomes}. Ajustei seu carrinho.', faltou=faltou), 409

    # 1º o celular: quem já tem esse número cadastrado (sorteio, balcão, pedido antigo) é a mesma pessoa,
    # mesmo que agora digite o nome curto ou o endereço de outro jeito
    cliente = None
    if whats:
        mesmos = Cliente.query.filter(Cliente.whatsapp == whats, Cliente.padrao.is_(False)).order_by(Cliente.id).all()
        cliente = next((c for c in mesmos if bloco and c.bloco == bloco and c.apartamento == apto), None) \
            or (mesmos[0] if mesmos else None)
        if cliente is not None and bloco and apto and not cliente.apartamento:
            cliente.bloco, cliente.apartamento = bloco, apto
    if cliente is None and bloco and apto:
        # mesma regra do sorteio: nome + bloco + apto (ou o celular de quem pediu antes sem apto) = mesmo cliente
        cliente = achar_ou_criar_cliente(nome, whats, bloco, apto, origem='loja')
    elif cliente is None:
        # família / outro endereço: mesmo nome ainda sem celular
        chave = chave_nome(nome)
        cliente = next(
            (c for c in Cliente.query.filter(Cliente.padrao.is_(False), db.or_(Cliente.whatsapp.is_(None), Cliente.whatsapp == ''))
             .order_by(Cliente.id) if chave_nome(c.nome) == chave), None)
        if cliente is not None and whats and not cliente.whatsapp:
            cliente.whatsapp = whats
        if cliente is None:
            cliente = Cliente(nome=nome, whatsapp=whats or None, origem='loja', criado_em=datetime.now())
            db.session.add(cliente)
            db.session.flush()

    pedido = Pedido(cliente_id=cliente.id, criado_em=agora(), origem='loja', codigo=secrets.token_urlsafe(9),
                    entrega=entrega, pagamento=pagamento,
                    # cliente já cadastrado com outro nome (ex.: alguém da mesma casa): guarda o nome digitado
                    # ("Kethleen" para "Kethleen Kristine Trapp" é a mesma pessoa: não anota)
                    observacao=None if (chave_nome(cliente.nome) + ' ').startswith(chave_nome(nome) + ' ')
                    else f'Nome no pedido: {nome}'[:255])
    if agendado is not None:                    # feito com a loja fechada: entra para a próxima entrega
        pedido.previsao = agendado.date()
        pedido.observacao = (f'Agendado para {_quando(agendado)}' + (f' · {pedido.observacao}' if pedido.observacao else ''))[:255]
    linhas = linhas_do_carrinho(pedidos_itens, produtos)
    # "leve N itens, ganhe X%": vem antes do cupom (com cupom, só vale a regra marcada "junto com cupom")
    from app import desconto_qtd
    tem_cupom = bool((dados.get('cupom') or '').strip())
    linhas, regra_qtd, desconto_qtd_v = desconto_qtd.aplicar(linhas, 'loja', tem_cupom=tem_cupom)
    if regra_qtd is not None:
        pedido.desconto_qtd_id, pedido.desconto_qtd = regra_qtd.id, desconto_qtd_v
    # cupom: conferido de novo aqui (limite por cliente só dá para ver agora que o cliente é conhecido)
    cupom = None
    if (dados.get('cupom') or '').strip():
        from app import cupons as cp
        cupom = cp.achar(dados.get('cupom'))
        if cupom is not None:
            cupom = Cupom.query.filter_by(id=cupom.id).with_for_update().first()   # 2 pedidos ao mesmo tempo
        try:
            cp.checar(cupom, 'loja', cliente)
            desconto = cp.calcular(cupom, linhas)
        except cp.CupomInvalido as e:
            db.session.rollback()
            return jsonify(erro=f'Cupom: {e} Tire o cupom ou ajuste o carrinho.', cupom_erro=str(e)), 409
        linhas = cp.distribuir(cupom, linhas, desconto)
        pedido.cupom_id, pedido.desconto_cupom = cupom.id, desconto
    for l in linhas:
        pedido.itens.append(PedidoItem(produto_id=l['produto'].id, quantidade=l['qtd'], preco_unitario=l['preco'],
                                       combo_id=l['combo_id'], combo_grupo=l['grupo']))
    db.session.add(pedido)
    if cupom is not None:
        db.session.flush()
        cp.registrar_uso(cupom, desconto, cliente_id=cliente.id, pedido_id=pedido.id)
    db.session.commit()
    return jsonify(ok=True, url=url_for('loja.ver_pedido', codigo=pedido.codigo, novo=1))


def linhas_do_carrinho(pedidos_itens, produtos):
    """{produto_id: qtd} -> linhas com o preço que vale na loja (Black, isca e combos já aplicados).
    Combos ("4 por 12") entram sozinhos; cada unidade continua sendo do seu produto.
    Isca da Black (ex.: R$ 0,01) só vale com outro produto no carrinho; sozinha sai pelo preço normal."""
    tem_outro = any(not eh_isca(produtos[pid]) for pid in pedidos_itens)
    preco_de = {pid: preco_no_carrinho(produtos[pid], tem_outro) for pid in pedidos_itens}
    grupos, resto = aplicar_combos([(pid, q, preco_de[pid]) for pid, q in pedidos_itens.items()],
                                   [combo_dict(c) for c in combos_validos('loja')])
    linhas = []
    for n, g in enumerate(grupos, 1):
        for pid, q, preco in g['linhas']:
            linhas.append({'produto': produtos[pid], 'qtd': q, 'preco': preco, 'combo_id': g['combo']['id'], 'grupo': n})
    for pid, q in resto.items():
        linhas.append({'produto': produtos[pid], 'qtd': q, 'preco': preco_de[pid], 'combo_id': None, 'grupo': None})
    return linhas


_cupom_ip = defaultdict(deque)
LIMITE_CUPOM = 30                        # tentativas por IP a cada 10 min: sobra para quem digita errado, barra chute


@bp.route('/cupom', methods=['POST'])
def conferir_cupom():
    """Carrinho da loja: confere o cupom e devolve o desconto (o mesmo cálculo do pedido)."""
    from app import cupons as cp
    agora_ts, fila = time.time(), _cupom_ip[_ip()]
    while fila and fila[0] < agora_ts - 600:
        fila.popleft()
    if len(fila) >= LIMITE_CUPOM:
        return jsonify(ok=False, erro='Muitas tentativas. Espere alguns minutos.'), 429
    fila.append(agora_ts)
    dados = request.get_json(silent=True) or {}
    itens = {}
    for it in (dados.get('itens') or [])[:MAX_ITENS]:
        try:
            pid, q = int(it.get('id')), int(it.get('qtd'))
        except (TypeError, ValueError, AttributeError):
            return jsonify(ok=False, erro='Carrinho inválido. Recarregue a página.'), 400
        if q > 0:
            itens[pid] = itens.get(pid, 0) + q
    produtos = {p.id: p for p in Produto.query.filter(Produto.id.in_(itens)).all()} if itens else {}
    itens = {pid: q for pid, q in itens.items() if pid in produtos and produtos[pid].na_loja}
    cupom = cp.achar(dados.get('codigo'))
    try:
        cp.checar(cupom, 'loja')
        if not itens:
            raise cp.CupomInvalido('Coloque produtos no carrinho para usar o cupom.')
        from app import desconto_qtd
        linhas, _, _ = desconto_qtd.aplicar(linhas_do_carrinho(itens, produtos), 'loja', tem_cupom=True)
        desconto = cp.calcular(cupom, linhas)
    except cp.CupomInvalido as e:
        return jsonify(ok=False, erro=str(e))
    return jsonify(cp.resposta(cupom, desconto))


# ---------------------------------------------------------------- analisador de tráfego (público, só grava)

_eventos_ip = defaultdict(deque)
LIMITE_EVENTOS = 300                     # por IP a cada 10 min: sobra para uma pessoa, segura um robô
TIPOS_ACEITOS = set(TIPOS_EVENTO) | {'presenca'}   # presenca = "estou com a loja aberta" (1x/min, para o "Na loja agora")
ROBOS = re.compile(r'bot|crawl|spider|slurp|preview|facebookexternalhit|whatsapp|headless|lighthouse|curl|wget|python',
                   re.I)


def _dispositivo(ua):
    if re.search(r'iPad|Tablet', ua):
        return 'tablet'
    return 'celular' if re.search(r'Mobi|Android|iPhone', ua) else 'computador'


@bp.route('/evento', methods=['POST'])
def evento():
    """Recebe acessos e cliques do rastreio.js. Sempre responde 204: estatística nunca quebra a página."""
    ua = request.user_agent.string or ''
    if not ua or ROBOS.search(ua):
        return '', 204
    fila, agora_s = _eventos_ip[_ip()], time.monotonic()
    while fila and agora_s - fila[0] > JANELA:
        fila.popleft()
    if len(fila) >= LIMITE_EVENTOS:
        return '', 204
    dados = request.get_json(force=True, silent=True)
    if not isinstance(dados, dict) or dados.get('w'):     # w = navigator.webdriver: navegador automatizado (robô)
        return '', 204
    visitante = re.sub(r'[^a-f0-9]', '', str(dados.get('v') or ''))[:24]
    if len(visitante) != 24:
        return '', 204
    origem = re.sub(r'[^a-z0-9._-]', '', str(dados.get('o') or '').lower())[:40] or 'direto'
    pagina = str(dados.get('p') or '')
    pagina = pagina if pagina in ('loja', 'pedido', 'fechada', 'sorteio') else None
    disp, momento = _dispositivo(ua), agora()
    eventos = dados.get('eventos') if isinstance(dados.get('eventos'), list) else []
    for ev in eventos[:10]:
        if not isinstance(ev, dict) or ev.get('t') not in TIPOS_ACEITOS:
            continue
        try:
            pid = int(ev['id']) if ev.get('id') is not None else None
        except (TypeError, ValueError):
            pid = None
        alvo = re.sub(r'\s+', ' ', str(ev.get('a') or '')).strip()[:120] or None
        fila.append(agora_s)
        db.session.add(LojaEvento(criado_em=momento, visitante=visitante, tipo=ev['t'], alvo=alvo, produto_id=pid,
                                  pagina=pagina, origem=origem, dispositivo=disp))
    db.session.commit()
    return '', 204


@bp.route('/p/<codigo>')
def ver_pedido(codigo):
    if not re.fullmatch(r'[A-Za-z0-9_-]{8,16}', codigo):
        abort(404)
    pedido = Pedido.query.filter_by(codigo=codigo, origem='loja').first_or_404()
    emp = Empresa.atual()
    pix_txt = qr = None
    if pedido.pagamento == 'Pix' and pedido.status == 'aberto' and _pix_ok(emp):
        pix_txt = pix.payload(emp.pix_chave, emp.pix_nome, emp.pix_cidade, pedido.total, txid=f'PED{pedido.id}')
        qr = pix.qr_svg(pix_txt)
    zap = _whatsapp_loja(emp)
    link_zap = None
    if zap:
        linhas = [f'Olá! Fiz o pedido #{pedido.id} na loja:']
        for bloco in agrupar(pedido.itens):
            if bloco[0] == 'combo':
                linhas.append(f'• {bloco[1].tipo} {bloco[1].nome}: ' + ', '.join(f'{it.quantidade}x {it.produto.nome}' for it in bloco[2]))
            else:
                linhas.append(f'• {bloco[1].quantidade}x {bloco[1].produto.nome}')
        linhas += [f'Total: R$ {pedido.total:.2f}'.replace('.', ','), f'Entrega: {pedido.entrega}',
                   f'Pagamento: {pedido.pagamento}']
        horario = emp.horario_texto(pedido.criado_em)
        if horario:
            linhas.append(f'Entregas: das {horario}')
        linhas += ['', 'https://' + request.host + url_for('loja.ver_pedido', codigo=codigo)]
        link_zap = f'https://wa.me/{zap}?text={quote(chr(10).join(linhas))}'
    return render_template('loja/pedido.html', pedido=pedido, empresa=emp, pix_txt=pix_txt, qr=qr, blocos=agrupar(pedido.itens),
                           link_zap=link_zap, STATUS=STATUS_CLIENTE, novo=request.args.get('novo') == '1')


# ---------------------------------------------------------------- administração (com login)

@bp_admin.route('/', methods=['GET', 'POST'])
def config():
    emp = Empresa.atual()
    if request.method == 'POST':
        modo = request.form.get('loja_modo')
        if modo in ('auto', 'aberta', 'fechada'):
            emp.loja_modo = modo
        grade = []
        for i, nome in enumerate(DIAS_NOMES):
            if request.form.get(f'dia{i}_aberto') != '1':
                grade.append(None)
                continue
            try:
                abre = datetime.strptime(request.form.get(f'dia{i}_abre') or '', '%H:%M').time()
                fecha = datetime.strptime(request.form.get(f'dia{i}_fecha') or '', '%H:%M').time()
            except ValueError:
                db.session.rollback()
                flash(f'Horário de {nome} inválido.', 'danger')
                return redirect(url_for('loja_admin.config'))
            if abre == fecha:
                db.session.rollback()
                flash(f'{nome.capitalize()}: o horário de abrir e de fechar não podem ser iguais.', 'danger')
                return redirect(url_for('loja_admin.config'))
            grade.append((abre, fecha))
        if emp.loja_modo == 'auto' and not any(grade):
            db.session.rollback()
            flash('No automático, deixe pelo menos um dia aberto.', 'danger')
            return redirect(url_for('loja_admin.config'))
        emp.loja_grade = grade
        emp.loja_aviso = (request.form.get('loja_aviso') or '').strip()[:300] or None
        zap = re.sub(r'\D', '', request.form.get('loja_whatsapp') or '')
        if zap.startswith('55') and len(zap) in (12, 13):
            zap = zap[2:]
        if zap and len(zap) not in (10, 11):
            flash('WhatsApp da loja: informe DDD + número.', 'danger')
            return redirect(url_for('loja_admin.config'))
        emp.loja_whatsapp = zap or None
        chave = (request.form.get('pix_chave') or '').strip()
        emp.pix_chave = pix.normalizar_chave(chave)[:77] if chave else None
        emp.pix_nome = (request.form.get('pix_nome') or '').strip()[:25] or None
        emp.pix_cidade = (request.form.get('pix_cidade') or '').strip()[:15] or None
        db.session.commit()
        aberta, proxima = emp.loja_situacao()
        msg = {'auto': 'Automático: ' + ('aberta agora.' if aberta else f'fechada agora, abre {_quando(proxima)}.'),
               'aberta': 'Loja ABERTA até você fechar.', 'fechada': 'Loja FECHADA até você abrir.'}[emp.loja_modo]
        flash('Salvo. ' + msg, 'success' if aberta else 'info')
        return redirect(url_for('loja_admin.config'))

    livre = estoque_livre()
    filtro = request.args.get('ver', 'estoque')
    todas = [{'p': p, 'livre': livre(p)} for p in Produto.query.order_by(Produto.categoria, Produto.nome).all()]
    na_vitrine = sum(1 for l in todas if l['p'].na_loja and l['livre'] > 0 and l['p'].preco > 0)
    if filtro == 'estoque':
        linhas = [l for l in todas if l['p'].quantidade > 0]
    elif filtro == 'sem-foto':
        linhas = [l for l in todas if l['p'].quantidade > 0 and l['p'].foto is None]
    else:
        filtro, linhas = 'todos', todas
    exemplo_pix = None
    if _pix_ok(emp):
        exemplo_pix = pix.payload(emp.pix_chave, emp.pix_nome, emp.pix_cidade, 1.00, txid='TESTE')
    aberta, proxima = emp.loja_situacao()
    return render_template('loja_admin.html', empresa=emp, linhas=linhas, aberta=aberta, proxima=_quando(proxima),
                           DIAS=DIAS_SEMANA, DIAS_NOMES=DIAS_NOMES, filtro=filtro, na_vitrine=na_vitrine,
                           exemplo_pix=exemplo_pix, qr_exemplo=pix.qr_svg(exemplo_pix) if exemplo_pix else None)


@bp_admin.route('/produto/<int:id>', methods=['POST'])
def salvar_produto(id):
    p = db.get_or_404(Produto, id)
    acao = request.form.get('acao')
    if acao == 'foto':
        arq = request.files.get('foto')
        dados = arq.read(FOTO_MAX + 1) if arq else b''
        mime = next((m for assinatura, m in MIMES_FOTO.items() if dados.startswith(assinatura)), None)
        if not dados or mime is None:
            return jsonify(erro='Envie uma imagem JPG, PNG ou WebP.'), 400
        if len(dados) > FOTO_MAX:
            return jsonify(erro='Imagem grande demais (máx. 1,5 MB).'), 400
        if p.foto is None:
            p.foto = ProdutoFoto(dados=dados, mime=mime, atualizado_em=datetime.now())
        else:
            p.foto.dados, p.foto.mime, p.foto.atualizado_em = dados, mime, datetime.now()
        db.session.commit()
        return jsonify(ok=True, url=url_for('loja.foto', id=p.id, v=p.foto.versao))
    if acao == 'tirar_foto':
        p.foto = None
        db.session.commit()
        return jsonify(ok=True)
    if acao == 'dados':
        p.na_loja = request.form.get('na_loja') == '1'
        p.descricao = (request.form.get('descricao') or '').strip()[:300] or None
        db.session.commit()
        return jsonify(ok=True)
    abort(400)


def pedidos_loja_novos():
    """Para o selo no menu: pedidos da loja em aberto."""
    return Pedido.query.filter_by(origem='loja', status='aberto').count()


@bp_admin.route('/alarme')
def alarme():
    """Consultado a cada 15 s pelas telas do PDV (static/js/alarme.js): chegou pedido da loja depois de `desde`?"""
    desde = request.args.get('desde', type=int)
    ultimo = db.session.query(db.func.max(Pedido.id)).filter(Pedido.origem == 'loja').scalar() or 0
    novos = []
    if desde is not None and ultimo > desde:
        for p in (Pedido.query.filter(Pedido.origem == 'loja', Pedido.status == 'aberto', Pedido.id > desde)
                  .order_by(Pedido.id).limit(5)):
            novos.append({'id': p.id, 'cliente': p.cliente.nome, 'entrega': p.entrega or '', 'total': p.total,
                          'itens': sum(i.quantidade for i in p.itens), 'hora': p.criado_em.strftime('%H:%M')})
    resp = jsonify(ultimo=ultimo, abertos=pedidos_loja_novos(), novos=novos)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ---------------------------------------------------------------- relatório de acessos (com login)

PERIODOS = {'hoje': ('Hoje', 1), '7': ('7 dias', 7), '30': ('30 dias', 30), '90': ('90 dias', 90)}
GUARDAR_DIAS = 400
AGORA_MIN = 3          # "na loja agora" = deu sinal nos últimos 3 min (o site manda presença a cada 1 min)


def _contagem(pares):
    """[(chave, visitante)] -> [(chave, visitantes distintos, cliques)] do maior para o menor."""
    vis, cliques = defaultdict(set), defaultdict(int)
    for chave, v in pares:
        vis[chave].add(v)
        cliques[chave] += 1
    return sorted(((k, len(vis[k]), cliques[k]) for k in vis), key=lambda x: (-x[1], -x[2], str(x[0])))


def _na_loja_agora():
    """Quem está com a loja aberta agora: um item por aparelho, o mais recente primeiro."""
    momento = agora()
    evs = (LojaEvento.query.filter(LojaEvento.criado_em >= momento - timedelta(minutes=AGORA_MIN))
           .order_by(LojaEvento.criado_em).all())
    pessoas = {}
    for e in evs:
        p = pessoas.setdefault(e.visitante, {'visitante': e.visitante, 'pagina': None})
        p.update(ultimo=e.criado_em, pagina=e.pagina or p['pagina'], dispositivo=e.dispositivo, origem=e.origem)
    for p in pessoas.values():
        p['min'] = max(int((momento - p['ultimo']).total_seconds() // 60), 0)
        p['carrinho'] = p['pedido'] = 0
    if pessoas:   # o que fizeram nesta visita (última meia hora)
        for v, tipo, n in (db.session.query(LojaEvento.visitante, LojaEvento.tipo, db.func.count())
                           .filter(LojaEvento.criado_em >= momento - timedelta(minutes=30),
                                   LojaEvento.tipo.in_(('adicionar', 'pedido')), LojaEvento.visitante.in_(list(pessoas)))
                           .group_by(LojaEvento.visitante, LojaEvento.tipo)):
            pessoas[v]['carrinho' if tipo == 'adicionar' else 'pedido'] = n
    return sorted(pessoas.values(), key=lambda p: p['ultimo'], reverse=True)


@bp_admin.route('/acessos/agora')
def acessos_agora():
    """Só o quadro "Na loja agora" (a tela de acessos busca a cada 15 s)."""
    resp = Response(render_template('_acessos_agora.html', na_loja=_na_loja_agora(), AGORA_MIN=AGORA_MIN))
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@bp_admin.route('/acessos')
def acessos():
    periodo = request.args.get('periodo', '7')
    if periodo not in PERIODOS:
        periodo = '7'
    _, dias = PERIODOS[periodo]
    agora_ = agora()
    hoje = agora_.replace(hour=0, minute=0, second=0, microsecond=0)
    inicio = hoje - timedelta(days=dias - 1)

    # limpeza: estatística antiga não serve para nada e só ocupa o banco
    LojaEvento.query.filter(LojaEvento.criado_em < hoje - timedelta(days=GUARDAR_DIAS)).delete(synchronize_session=False)
    LojaEvento.query.filter(LojaEvento.tipo == 'presenca',   # presença só serve para o "agora"
                            LojaEvento.criado_em < agora_ - timedelta(days=1)).delete(synchronize_session=False)
    db.session.commit()

    eventos = (LojaEvento.query.filter(LojaEvento.criado_em >= inicio, LojaEvento.tipo != 'presenca')
               .order_by(LojaEvento.criado_em).limit(300_000).all())
    visitas = [e for e in eventos if e.tipo == 'visita']
    quem = lambda tipo: {e.visitante for e in eventos if e.tipo == tipo}
    visitantes = {e.visitante for e in visitas}
    ja_vieram = {v for (v,) in db.session.query(LojaEvento.visitante).filter(
        LojaEvento.criado_em < inicio, LojaEvento.visitante.in_(visitantes)).distinct()} if visitantes else set()

    funil = [('Entraram na loja', len({e.visitante for e in visitas if e.pagina in ('loja', None)})),
             ('Adicionaram algo ao carrinho', len(quem('adicionar'))),
             ('Abriram o carrinho', len(quem('carrinho'))),
             ('Fizeram pedido', len(quem('pedido')))]

    # visitantes por dia (ou por hora, se o período é só hoje)
    serie = []
    if dias == 1:
        for h in range(agora_.hour + 1):
            serie.append((f'{h:02d}h', len({e.visitante for e in visitas if e.criado_em.hour == h})))
    else:
        por_dia = defaultdict(set)
        for e in visitas:
            por_dia[e.criado_em.date()].add(e.visitante)
        for i in range(dias):
            d = (inicio + timedelta(days=i)).date()
            serie.append((f'{DIAS_SEMANA[d.weekday()]} {d:%d/%m}', len(por_dia.get(d, ()))))   # eixo mostra só dd/mm
    pico = []
    if dias > 1:
        por_hora = defaultdict(set)
        for e in visitas:
            por_hora[e.criado_em.hour].add(e.visitante)
        pico = [(f'{h:02d}h', len(por_hora.get(h, ()))) for h in range(24)]

    # primeira origem e aparelho de cada visitante no período
    origem_de, aparelho_de = {}, {}
    for e in visitas:
        origem_de.setdefault(e.visitante, e.origem or 'direto')
        aparelho_de.setdefault(e.visitante, e.dispositivo or '?')

    pedidos_reais = Pedido.query.filter(Pedido.origem == 'loja', Pedido.criado_em >= inicio,
                                        Pedido.status != 'cancelado').all()
    # rejeição: entrou na loja e saiu sem tocar em nada (nem rolar para categoria, combo, produto, carrinho)
    na_loja_vis = {e.visitante for e in visitas if e.pagina in ('loja', None)}
    mexeram = {e.visitante for e in eventos if e.tipo != 'visita'}
    sairam = len(na_loja_vis - mexeram)
    pediram = quem('pedido')
    pedidos_origem = defaultdict(int)
    for v in pediram:
        pedidos_origem[origem_de.get(v, 'direto')] += 1
    cards = {
        'visitantes': len(visitantes),
        'novos': len(visitantes - ja_vieram),
        'voltaram': len(visitantes & ja_vieram),
        'paginas': len(visitas),
        'fechada': len({e.visitante for e in visitas if e.pagina == 'fechada'}),
        'pedidos': len(pedidos_reais),
        'vendido': round(sum(p.total for p in pedidos_reais), 2),
        'conversao': round(100 * len(quem('pedido')) / len(visitantes), 1) if visitantes else 0,
        'sairam': sairam,
        'rejeicao': round(100 * sairam / len(na_loja_vis)) if na_loja_vis else 0,
    }
    return render_template(
        'loja_acessos.html', periodo=periodo, PERIODOS=PERIODOS, cards=cards, funil=funil, serie=serie, pico=pico,
        produtos=_contagem((e.alvo or f'Produto {e.produto_id}', e.visitante) for e in eventos if e.tipo == 'adicionar'),
        categorias=_contagem((e.alvo or 'Tudo', e.visitante) for e in eventos if e.tipo == 'categoria'),
        cliques=_contagem((TIPOS_EVENTO[e.tipo] + (f' — {e.alvo}' if e.tipo == 'clique' and e.alvo else ''), e.visitante)
                          for e in eventos if e.tipo not in ('visita', 'adicionar', 'categoria')),
        origens=_contagem((o, v) for v, o in origem_de.items()), pedidos_origem=dict(pedidos_origem),
        aparelhos=_contagem((a, v) for v, a in aparelho_de.items()),
        recentes=list(reversed(eventos[-40:])), TIPOS=TIPOS_EVENTO, na_loja=_na_loja_agora(), AGORA_MIN=AGORA_MIN, momento=agora_)
