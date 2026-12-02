/* Desconto por quantidade ("leve 5 itens, ganhe 5%"): mesma regra do servidor (app/desconto_qtd.py — mexeu num, mexa no outro).
   linhas: [{qtd, preco, tabela}]  (tabela = unidade a preço de tabela: fora de combo, Black, isca e preço mexido)
   regras: [{id, nome, minimo, percentual, acumula, com_cupom, titulo}]
   Devolve {regra, desconto, proxima: {regra, falta} | null}. */
window.DescontoQtd = (function () {
    'use strict';
    const elegivel = (r, l) => l.preco > 0 && (r.acumula || l.tabela);

    function calcular(r, linhas) {
        let unidades = 0, baseC = 0;
        linhas.forEach(l => {
            if (!elegivel(r, l)) return;
            unidades += l.qtd;
            baseC += l.qtd * Math.round(l.preco * 100);
        });
        return {unidades, desconto: Math.floor(baseC * r.percentual / 100 + 0.5) / 100};
    }

    function melhor(linhas, regras, temCupom) {
        let regra = null, desconto = 0, proxima = null;
        const usaveis = (regras || []).filter(r => !(temCupom && !r.com_cupom));
        usaveis.forEach(r => {
            const c = calcular(r, linhas);
            if (c.unidades >= r.minimo && c.desconto > 0 && (!regra || r.percentual > regra.percentual)) {
                regra = r; desconto = c.desconto;
            }
        });
        // "faltam 2 itens para ganhar 5%": a próxima faixa maior que a atual, a mais perto de alcançar
        usaveis.forEach(r => {
            if (regra && r.percentual <= regra.percentual) return;
            const c = calcular(r, linhas);
            if (!linhas.length || c.unidades >= r.minimo) return;
            const falta = r.minimo - c.unidades;
            if (!proxima || falta < proxima.falta || (falta === proxima.falta && r.percentual > proxima.regra.percentual)) {
                proxima = {regra: r, falta};
            }
        });
        return {regra, desconto, proxima};
    }

    return {melhor};
})();
