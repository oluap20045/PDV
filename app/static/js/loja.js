/* Loja online: carrinho no aparelho (localStorage), pedido por POST /loja/pedido */
(function () {
    'use strict';
    const produtos = {};
    JSON.parse(document.getElementById('dados-produtos').textContent).forEach(p => { produtos[p.id] = p; });
    const elCombos = document.getElementById('dados-combos');
    const COMBOS = elCombos ? JSON.parse(elCombos.textContent) : [];
    const elQtd = document.getElementById('dados-regras-qtd');
    const REGRAS_QTD = elQtd ? JSON.parse(elQtd.textContent) : [];

    const guardar = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* aba anônima */ } };
    const ler = (k, padrao) => { try { return JSON.parse(localStorage.getItem(k)) || padrao; } catch (e) { return padrao; } };
    const reais = v => v.toFixed(2).replace('.', ',');
    const $ = s => document.querySelector(s);
    const rastro = (...a) => { if (window.lojaRastro) window.lojaRastro(...a); };   // analisador de tráfego (rastreio.js)

    // carrinho salvo: descarta o que sumiu da vitrine e respeita o estoque de agora
    let carrinho = {};
    Object.entries(ler('loja-carrinho', {})).forEach(([id, q]) => {
        if (produtos[id]) carrinho[id] = Math.min(q, produtos[id].max);
    });

    function definir(id, q) {
        q = Math.max(0, Math.min(q, produtos[id] ? produtos[id].max : 0));
        if (q) carrinho[id] = q; else delete carrinho[id];
        guardar('loja-carrinho', carrinho);
        desenhar();
    }

    function controle(id) {
        const q = carrinho[id] || 0;
        const el = document.querySelector(`[data-controle="${id}"]`);
        if (!el) return;
        if (!q) {
            el.innerHTML = '<button type="button" class="adicionar">Adicionar</button>';
        } else {
            const cheio = q >= produtos[id].max;
            el.innerHTML = `<button type="button" class="menos" aria-label="Tirar um">−</button>
                <span class="num" aria-live="polite">${q}</span>
                <button type="button" class="mais" aria-label="Mais um" ${cheio ? 'disabled' : ''}>+</button>`;
        }
    }

    const reaisCurto = v => (Math.round(v * 100) % 100 === 0 ? String(Math.round(v)) : reais(v));
    const oferta = c => (c.promocao ? `por R$ ${reaisCurto(c.preco)}` : `${c.quantidade} por R$ ${reaisCurto(c.preco)}`);

    // Black Friday: a "isca" (ex.: R$ 0,01) só vale com outro produto (não isca) no carrinho; sozinha, preço normal
    // (mesma regra do servidor: loja.preco_no_carrinho)
    const temOutro = () => Object.keys(carrinho).some(id => !produtos[id].isca);
    const precoDe = (id, outro) => (produtos[id].isca && !outro ? produtos[id].de : produtos[id].preco);

    // combos "leve N por R$ X" (mesma regra do servidor: static/js/combos.js)
    function combos() {
        const outro = temOutro();
        const itens = Object.keys(carrinho).map(id => ({id: +id, qtd: carrinho[id], preco: precoDe(id, outro)}));
        return window.Combos ? Combos.aplicar(itens, COMBOS) : {grupos: [], resto: {}};
    }

    // "leve 5 itens, ganhe 5%": depois dos combos, antes do cupom (mesma regra do servidor: static/js/desconto_qtd.js)
    function descontoQtd(r) {
        if (!window.DescontoQtd || !REGRAS_QTD.length) return {regra: null, desconto: 0, proxima: null};
        const outro = temOutro();
        const linhas = [];
        r.grupos.forEach(g => g.linhas.forEach(l => linhas.push({qtd: l.qtd, preco: l.preco, tabela: false})));
        Object.entries(r.resto).forEach(([id, q]) => {
            if (q > 0) linhas.push({qtd: q, preco: precoDe(id, outro), tabela: !produtos[id].de && !produtos[id].isca});
        });
        return DescontoQtd.melhor(linhas, REGRAS_QTD, cupom.ok);
    }

    function desenharQtd(q) {
        const box = $('#carrinho-combos');
        if (q.regra) {
            const d = document.createElement('div');
            d.className = 'combo-linha qtd-linha';
            d.innerHTML = '<div><strong></strong><small></small></div><span class="economia"></span>';
            d.querySelector('strong').textContent = `🛍️ ${q.regra.percentual.toLocaleString('pt-BR')}% off por levar ${q.regra.minimo}+ itens`;
            d.querySelector('small').textContent = q.regra.nome;
            d.querySelector('.economia').textContent = `− R$ ${reais(q.desconto)}`;
            box.appendChild(d);
        }
        if (q.proxima) {
            const d = document.createElement('p');
            d.className = 'combo-falta qtd-falta';
            const f = q.proxima.falta;
            d.textContent = `🛍️ Falta${f > 1 ? 'm' : ''} ${f} ${f > 1 ? 'itens' : 'item'} para ganhar ${q.proxima.regra.percentual.toLocaleString('pt-BR')}% de desconto no carrinho`;
            box.appendChild(d);
        }
    }

    function desenharCombos(r) {
        const box = $('#carrinho-combos');
        box.innerHTML = '';
        r.grupos.forEach(g => {
            const qtdPorId = {};
            g.linhas.forEach(l => { qtdPorId[l.id] = (qtdPorId[l.id] || 0) + l.qtd; });
            const d = document.createElement('div');
            d.className = 'combo-linha';
            d.innerHTML = '<div><strong></strong><small></small></div><span class="economia"></span>';
            d.querySelector('strong').textContent = `${g.combo.promocao ? '🏷️ Promoção:' : '🎁'} ${g.combo.rotulo || g.combo.nome} · ${oferta(g.combo)}`;
            d.querySelector('small').textContent = Object.entries(qtdPorId).map(([id, q]) => `${q}× ${produtos[id].nome}`).join(', ');
            d.querySelector('.economia').textContent = `− R$ ${reais(g.economia)}`;
            box.appendChild(d);
        });
        (window.Combos ? Combos.faltando(r.resto, COMBOS) : []).forEach(f => {
            const d = document.createElement('p');
            d.className = 'combo-falta';
            d.textContent = `Falta${f.falta > 1 ? 'm' : ''} ${f.falta} para fechar o combo ${f.combo.rotulo || f.combo.nome} (${f.combo.quantidade} por R$ ${reaisCurto(f.combo.preco)})`;
            box.appendChild(d);
        });
    }

    // cupom: o servidor calcula (POST /loja/cupom) a cada mudança do carrinho; o mesmo cálculo vale no pedido
    const URL_CUPOM = document.getElementById('form-pedido').dataset.cupom || 'cupom';
    const cupom = {codigo: '', ok: false, desconto: 0, titulo: '', timer: null, seq: 0};
    function statusCupom(texto, ok) {
        const el = $('#cupom-status');
        el.textContent = texto || '';
        el.className = 'cupom-status ' + (ok ? 'ok' : 'erro');
    }
    function mostrarCupom() {
        const linha = $('#cupom-linha');
        linha.hidden = !(cupom.codigo && cupom.ok);
        $('#cupom-det').hidden = !linha.hidden;
        if (!linha.hidden) {
            linha.querySelector('strong').textContent = `🎟️ Cupom ${cupom.codigo}`;
            linha.querySelector('small').textContent = cupom.titulo;
            linha.querySelector('.economia').textContent = `− R$ ${reais(cupom.desconto)}`;
        }
    }
    function conferirCupom(imediato) {
        clearTimeout(cupom.timer);
        if (!cupom.codigo) return;
        cupom.timer = setTimeout(async () => {
            const minha = ++cupom.seq;
            let r;
            try {
                const resp = await fetch(URL_CUPOM, {method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({codigo: cupom.codigo, itens: Object.entries(carrinho).map(([id, qtd]) => ({id: +id, qtd}))})});
                r = await resp.json().catch(() => ({}));
            } catch (e) { r = {ok: false, erro: 'Sem conexão para conferir o cupom.'}; }
            if (minha !== cupom.seq) return;
            cupom.ok = !!r.ok;
            cupom.desconto = r.ok ? r.desconto : 0;
            cupom.titulo = r.titulo || '';
            statusCupom(r.ok ? '' : (r.erro || 'Cupom inválido.'), r.ok);
            if (r.ok) rastro('clique', 'Cupom aplicado: ' + cupom.codigo);
            desenhar(true);
        }, imediato ? 0 : 300);
    }
    function aplicarCupom(codigo) {
        cupom.codigo = String(codigo || '').replace(/\s+/g, '').toUpperCase().slice(0, 20);
        cupom.ok = false; cupom.desconto = 0;
        $('#cupom-codigo').value = cupom.codigo;
        guardar('loja-cupom', cupom.codigo);
        if (!cupom.codigo) { statusCupom('', true); desenhar(true); return; }
        statusCupom('Conferindo…', true);
        conferirCupom(true);
    }

    function desenhar(semCupom) {
        Object.keys(produtos).forEach(controle);
        const ids = Object.keys(carrinho);
        const qtd = ids.reduce((s, id) => s + carrinho[id], 0);
        const r = combos();
        desenharCombos(r);
        const q = descontoQtd(r);
        desenharQtd(q);
        const outro = temOutro();
        const total = Math.max(ids.reduce((s, id) => s + carrinho[id] * precoDe(id, outro), 0)
            - r.grupos.reduce((s, g) => s + g.economia, 0) - q.desconto - (cupom.ok ? cupom.desconto : 0), 0);
        mostrarCupom();
        if (!semCupom && cupom.codigo) conferirCupom();
        $('#barra').hidden = !qtd;
        $('#barra-qtd').textContent = qtd;
        $('#barra-total').textContent = reais(total);
        $('#topo-qtd').hidden = !qtd;
        $('#topo-qtd').textContent = qtd;
        $('#carrinho-total').textContent = reais(total);
        $('#carrinho-itens').innerHTML = ids.length ? ids.map(id => {
            const p = produtos[id];
            return `<div class="linha" data-id="${id}">
                <div><div class="linha-nome"></div><div class="linha-preco">${carrinho[id]} × R$ ${reais(precoDe(id, outro))}</div>
                    ${p.isca ? `<div class="linha-isca${outro ? ' ok' : ''}">${outro ? `🎣 R$ ${reais(p.preco)} valendo!`
                        : `🎣 Adicione outro produto para levar por R$ ${reais(p.preco)}`}</div>` : ''}</div>
                <div class="qtd" data-linha="${id}">
                    <button type="button" class="menos" aria-label="Tirar um">−</button>
                    <span class="num">${carrinho[id]}</span>
                    <button type="button" class="mais" aria-label="Mais um" ${carrinho[id] >= p.max ? 'disabled' : ''}>+</button>
                </div></div>`;
        }).join('') : '<p class="carrinho-vazio">Carrinho vazio.</p>';
        // nome via textContent (nunca HTML vindo do cadastro)
        document.querySelectorAll('#carrinho-itens .linha').forEach(l => {
            l.querySelector('.linha-nome').textContent = produtos[l.dataset.id].nome;
        });
        $('#enviar').disabled = !ids.length;
    }

    // filtro da grade (categoria ou "sabores do combo"); o chip do combo só aparece quando é ele o filtro
    function filtrar(mostra, chipAtivo) {
        document.querySelectorAll('.chip').forEach(c => c.classList.toggle('ativo', c === chipAtivo));
        const chip = $('#chip-combo');
        if (chip) chip.hidden = chipAtivo !== chip;
        document.querySelectorAll('.produto').forEach(p => { p.hidden = !mostra(p); });
    }

    // ordenação da grade (preço já com a promoção; nome em ordem alfabética do português)
    const ORDENS = {
        cat: (a, b) => a.dataset.ordemCat - b.dataset.ordemCat,
        menor: (a, b) => a.dataset.preco - b.dataset.preco || a.dataset.ordem - b.dataset.ordem,
        maior: (a, b) => b.dataset.preco - a.dataset.preco || a.dataset.ordem - b.dataset.ordem,
        nome: (a, b) => a.querySelector('h3').textContent.localeCompare(b.querySelector('h3').textContent, 'pt-BR'),
    };
    function ordenar(modo) {
        const grade = $('#grade');
        if (!grade) return;
        const cards = [...grade.querySelectorAll('.produto')];
        cards.sort(ORDENS[modo] || ((a, b) => a.dataset.ordem - b.dataset.ordem));
        grade.append(...cards);
    }
    const seletor = $('#ordenar');
    if (seletor) {
        try { const salvo = localStorage.getItem('loja-ordem'); if (salvo && ORDENS[salvo]) seletor.value = salvo; } catch (e) { /* sem storage */ }
        if (seletor.value) ordenar(seletor.value);
        seletor.addEventListener('change', () => {
            ordenar(seletor.value);
            try { localStorage.setItem('loja-ordem', seletor.value); } catch (e) { /* sem storage */ }
            rastro('clique', 'Ordenar: ' + seletor.options[seletor.selectedIndex].text);
        });
    }

    document.addEventListener('click', ev => {
        const b = ev.target.closest('button');
        if (!b) return;
        const caixa = b.closest('[data-controle], [data-linha]');
        if (caixa) {
            const id = caixa.dataset.controle || caixa.dataset.linha;
            if (b.classList.contains('adicionar')) rastro('adicionar', produtos[id] && produtos[id].nome, id);
            if (b.classList.contains('adicionar') || b.classList.contains('mais')) definir(id, (carrinho[id] || 0) + 1);
            if (b.classList.contains('menos')) definir(id, (carrinho[id] || 0) - 1);
        }
        if (b.classList.contains('chip-presente')) {          // presentes de Natal: até R$ X, do mais caro ao mais barato
            const ate = +b.dataset.ate;
            rastro('categoria', 'Presente até R$ ' + ate);
            filtrar(p => +p.dataset.preco <= ate + 0.004, null);
            document.querySelectorAll('.chip-presente').forEach(c => c.classList.toggle('ativo', c === b));
            ordenar('maior');
            if (seletor) seletor.value = 'maior';
            ($('#lista-produtos') || $('#grade')).scrollIntoView({behavior: 'smooth', block: 'start'});
            return;
        }
        if (b.classList.contains('chip')) {
            document.querySelectorAll('.chip-presente').forEach(c => c.classList.remove('ativo'));
            const cat = b.id === 'chip-combo' ? '' : (b.dataset.cat || '');   // tocar no combo escolhido = ver tudo
            rastro('categoria', cat || 'Tudo');
            filtrar(p => !cat || p.dataset.cat === cat, cat ? b : document.querySelector('.chip[data-cat=""]'));
        }
        if (b.classList.contains('oferta')) {
            rastro('clique', 'Combo: ' + b.dataset.rotulo);
            const chip = $('#chip-combo');
            chip.textContent = '🏷️ ' + b.dataset.rotulo + '  ✕';
            filtrar(p => p.dataset.combos.split(' ').includes(b.dataset.oferta), chip);
            ($('.categorias') || $('#grade')).scrollIntoView({behavior: 'smooth', block: 'start'});
        }
    });

    const dialogo = $('#carrinho');
    const abrir = () => { $('#erro').hidden = true; rastro('carrinho'); dialogo.showModal(); };
    $('#barra').addEventListener('click', abrir);
    $('#abrir-carrinho').addEventListener('click', abrir);
    dialogo.addEventListener('click', ev => { if (ev.target === dialogo) dialogo.close(); });   // toque fora fecha

    // dados do cliente lembrados neste aparelho
    const form = $('#form-pedido');
    const cliente = ler('loja-cliente', {});
    if (cliente.nome) form.elements.nome.value = cliente.nome;
    if (cliente.whatsapp) form.elements.whatsapp.value = cliente.whatsapp;
    // guardado pela versão anterior do site: bloco/apto separados ou o texto "Bloco 3, apto 42"
    const endereco = cliente.endereco || (cliente.bloco && cliente.apartamento ? `Bloco ${cliente.bloco}, ap ${cliente.apartamento}` : cliente.entrega);
    if (endereco) form.elements.endereco.value = endereco;
    if (cliente.pagamento) {
        const r = form.querySelector(`input[name="pagamento"][value="${CSS.escape(cliente.pagamento)}"]`);
        if (r) r.checked = true;
    }

    function erro(msg) { const e = $('#erro'); e.textContent = msg; e.hidden = false; e.scrollIntoView({block: 'nearest'}); }

    form.addEventListener('submit', async ev => {
        ev.preventDefault();
        const f = form.elements;
        const dados = {
            nome: f.nome.value.trim(), whatsapp: f.whatsapp.value.trim(), endereco: f.endereco.value.trim(),
            pagamento: (form.querySelector('input[name="pagamento"]:checked') || {}).value || '',
            site: f.site.value,
            itens: Object.entries(carrinho).map(([id, qtd]) => ({id: +id, qtd})),
            cupom: cupom.ok ? cupom.codigo : '',
        };
        if (dados.nome.length < 2) return erro('Informe seu nome.');
        if (dados.whatsapp && !/^\d{10,11}$/.test(dados.whatsapp.replace(/\D/g, '').replace(/^55(?=\d{10,11}$)/, ''))) return erro('Confira o celular: DDD + número (ou deixe em branco).');
        if (dados.endereco.length < 3) return erro('Informe o endereço de entrega.');
        guardar('loja-cliente', {nome: dados.nome, whatsapp: dados.whatsapp, endereco: dados.endereco, pagamento: dados.pagamento});

        const botao = $('#enviar');
        botao.disabled = true;
        botao.textContent = 'Enviando…';
        try {
            const r = await fetch(form.dataset.acao || 'pedido', {
                method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(dados),
            });
            const resp = await r.json().catch(() => ({}));
            if (r.ok && resp.url) {
                const rc = combos();
                const total = Object.entries(carrinho).reduce((s, [id, q]) => s + q * produtos[id].preco, 0)
                    - rc.grupos.reduce((s, g) => s + g.economia, 0) - descontoQtd(rc).desconto - (cupom.ok ? cupom.desconto : 0);
                rastro('pedido', 'R$ ' + reais(total));
                guardar('loja-carrinho', {});
                guardar('loja-cupom', '');
                window.location.href = resp.url;
                return;
            }
            if (resp.faltou) {           // estoque mudou: ajusta o carrinho ao que tem
                resp.faltou.forEach(x => {
                    if (produtos[x.id]) { produtos[x.id].max = x.disponivel; definir(x.id, Math.min(carrinho[x.id] || 0, x.disponivel)); }
                });
            }
            if (resp.cupom_erro) {        // cupom deixou de valer (ex.: já usado por este cliente)
                cupom.ok = false; cupom.desconto = 0;
                statusCupom(resp.cupom_erro, false);
                desenhar(true);
            }
            erro(resp.erro || 'Não deu para enviar. Tente de novo.');
        } catch (e) {
            erro('Sem conexão. Confira a internet e tente de novo.');
        } finally {
            botao.disabled = !Object.keys(carrinho).length;
            botao.textContent = 'Fazer pedido';
        }
    });

    $('#cupom-aplicar').addEventListener('click', () => aplicarCupom($('#cupom-codigo').value));
    $('#cupom-codigo').addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); aplicarCupom($('#cupom-codigo').value); } });
    $('#cupom-tirar').addEventListener('click', () => { aplicarCupom(''); $('#cupom-det').open = true; });

    desenhar();
    // cupom no link (?cupom=NATAL10) ou guardado de antes
    const doLink = new URLSearchParams(location.search).get('cupom');
    const guardado = doLink || ler('loja-cupom', '');
    if (guardado) { $('#cupom-det').open = true; aplicarCupom(guardado); }
})();
