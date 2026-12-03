/* Vendas por estado: destaque cruzado entre o mapa e o ranking (o balão com os valores é o
   mesmo dos gráficos, em app.js, pelo atributo data-tip). Só mostra; não envia nada. */
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", function () {
    function mark(uf, on) {
      document.querySelectorAll('[data-uf="' + uf + '"]').forEach(function (el) {
        el.classList.toggle("is-hover", on);
      });
    }
    document.querySelectorAll(".uf-state, .uf-rank-item").forEach(function (el) {
      var title = el.querySelector("title");
      if (title) title.remove(); // o balão do painel substitui o do navegador
      ["mouseenter", "focus"].forEach(function (ev) { el.addEventListener(ev, function () { mark(el.dataset.uf, true); }); });
      ["mouseleave", "blur"].forEach(function (ev) { el.addEventListener(ev, function () { mark(el.dataset.uf, false); }); });
    });
  });
})();
