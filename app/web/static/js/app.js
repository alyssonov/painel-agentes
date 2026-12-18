// Pequenos comportamentos do painel (sem scripts inline, por causa da CSP).
// Botões "Editar" e "Responder eu mesmo" da fila de perguntas.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-acao]");
  if (!button) return;
  var card = button.closest("[data-card]");
  if (!card) return;
  var box = card.querySelector("textarea");
  if (!box) return;
  if (button.dataset.acao === "editar") {
    box.readOnly = false;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  } else if (button.dataset.acao === "eu-mesmo") {
    box.readOnly = false;
    box.value = "";
    box.focus();
  }
  card.classList.add("is-editing");
  var send = card.querySelector("[data-enviar]");
  if (send) send.textContent = "Enviar resposta";
});

// Contador de caracteres das respostas.
document.addEventListener("input", function (event) {
  var box = event.target;
  if (box.tagName !== "TEXTAREA") return;
  var counter = box.closest("[data-card]") && box.closest("[data-card]").querySelector("[data-contador]");
  if (counter) counter.textContent = box.value.length + " / " + box.maxLength;
});

// Botão de olho no login: mostra/esconde a senha.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-mostrar-senha]");
  if (!button) return;
  var input = button.parentElement.querySelector("[data-senha]");
  if (!input) return;
  var show = input.type === "password";
  input.type = show ? "text" : "password";
  button.setAttribute("aria-pressed", show ? "true" : "false");
  button.setAttribute("aria-label", show ? "Esconder senha" : "Mostrar senha");
});

// Gráficos: dica ao passar o mouse (ou focar com o teclado) em cada dia.
(function () {
  var tip = null;
  function show(target, x, y) {
    tip = document.getElementById("chart-tip");  // busca de novo: o gráfico pode ter sido atualizado
    if (!tip) return;
    tip.textContent = target.getAttribute("data-tip");
    tip.hidden = false;
    var left = Math.min(x + 12, window.innerWidth - tip.offsetWidth - 8);
    tip.style.left = left + "px";
    tip.style.top = (y - tip.offsetHeight - 12) + "px";
  }
  function hide() { if (tip) tip.hidden = true; }
  document.addEventListener("pointermove", function (event) {
    var target = event.target.closest && event.target.closest("[data-tip]");
    if (target) show(target, event.clientX, event.clientY); else hide();
  });
  document.addEventListener("focusin", function (event) {
    var target = event.target.closest && event.target.closest("[data-tip]");
    if (!target) return;
    var box = target.getBoundingClientRect();
    show(target, box.left + box.width / 2, box.top + 20);
  });
  document.addEventListener("focusout", hide);
})();

// Botões de opção com visual de "segmentos" (ex.: Precificação → tipo de cálculo).
document.addEventListener("change", function (event) {
  var radio = event.target;
  if (radio.type !== "radio") return;
  var group = radio.closest(".segmented");
  if (!group) return;
  group.querySelectorAll("label").forEach(function (label) {
    var input = label.querySelector("input");
    label.classList.toggle("is-active", !!(input && input.checked));
  });
});

// Precificação: botões de opção (chips) que preenchem um campo; "Selecionar todos".
document.addEventListener("click", function (event) {
  var chip = event.target.closest("[data-fill]");
  if (chip) {
    var input = document.getElementById(chip.dataset.fill);
    if (input) {
      if (chip.dataset.value !== "") input.value = chip.dataset.value;
      else { input.focus(); input.select(); }
    }
    if (chip.dataset.regime) {
      var regime = document.getElementById("regime");
      if (regime) regime.value = chip.dataset.regime;
    }
    var group = chip.closest(".chips");
    if (group) group.querySelectorAll(".chip-btn").forEach(function (b) { b.classList.toggle("is-active", b === chip); });
    return;
  }
  var all = event.target.closest("[data-select-all]");
  if (all) {
    var form = all.closest("form");
    if (form) form.querySelectorAll('input[name="' + all.dataset.selectAll + '"]').forEach(function (c) { c.checked = true; });
  }
});

// Botão "Imprimir" (lista de separação). Sem script inline por causa da CSP.
document.addEventListener("click", function (event) {
  if (event.target.closest("[data-imprimir]")) window.print();
});

// "Desmarcar todos" (precificação em massa).
document.addEventListener("click", function (event) {
  var none = event.target.closest("[data-select-none]");
  if (!none) return;
  var form = none.closest("form");
  if (form) form.querySelectorAll('input[name="' + none.dataset.selectNone + '"]').forEach(function (c) { c.checked = false; });
});

// Formulários de edição (data-salvar): o botão "Salvar" só fica ativo quando algo
// mudou. Assim, depois de salvar (a página volta com os valores novos), ele fica
// apagado e não dá a impressão de que nada foi salvo. Ao enviar: "Salvando…".
(function () {
  function snapshot(form) {
    var parts = [];
    new FormData(form).forEach(function (value, key) {
      if (key !== "csrf_token") parts.push(key + "=" + (typeof value === "string" ? value : value.name));
    });
    return parts.join("&");
  }

  function setup(form) {
    var buttons = Array.prototype.slice.call(form.querySelectorAll('button[type="submit"]'));
    if (!buttons.length) return;
    var initial = snapshot(form);
    var labels = buttons.map(function (b) { return b.textContent; });
    function update() {
      var changed = snapshot(form) !== initial;
      buttons.forEach(function (b, i) {
        b.disabled = !changed;
        b.textContent = labels[i];
        b.title = changed ? "" : "Nada mudou desde a última vez que foi salvo";
      });
    }
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    form.addEventListener("submit", function () {
      // Espera o envio começar antes de travar o botão (senão o navegador não envia).
      setTimeout(function () {
        buttons.forEach(function (b) { b.disabled = true; b.textContent = "Salvando…"; });
      }, 0);
    });
    // Voltar pelo navegador reabre a página guardada: refaz o estado.
    window.addEventListener("pageshow", function () { initial = snapshot(form); update(); });
    update();
  }

  document.querySelectorAll("form[data-salvar]").forEach(setup);
})();

// Menu lateral: guarda até onde ele foi rolado e volta para o mesmo lugar ao abrir outra
// tela (antes voltava para o topo a cada clique). Só muda se a pessoa rolar.
(function () {
  var menu = document.querySelector(".sidebar");
  if (!menu) return;
  var KEY = "menu-rolagem";
  try {
    var saved = sessionStorage.getItem(KEY);
    if (saved !== null) menu.scrollTop = parseInt(saved, 10) || 0;
  } catch (e) { /* navegação privada: segue sem lembrar */ }
  function save() {
    try { sessionStorage.setItem(KEY, String(menu.scrollTop)); } catch (e) { /* idem */ }
  }
  menu.addEventListener("scroll", save, { passive: true });
  window.addEventListener("pagehide", save);
})();

// Relógio do modo TV (atualiza a cada 10 s, no horário do computador).
(function () {
  var clock = document.querySelector("[data-relogio]");
  if (!clock) return;
  function tick() {
    var d = new Date();
    clock.textContent = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }
  tick();
  setInterval(tick, 10000);
})();


// --- Layout dinâmico (03/12/2026) -------------------------------------------------

// Aviso rápido no canto da tela (some sozinho).
function showToast(message, kind) {
  var box = document.getElementById("toasts");
  if (!box) {
    box = document.createElement("div");
    box.id = "toasts";
    box.className = "toasts";
    box.setAttribute("role", "status");
    box.setAttribute("aria-live", "polite");
    document.body.appendChild(box);
  }
  var toast = document.createElement("div");
  toast.className = "toast toast-" + (kind || "ok");
  toast.textContent = message;
  box.appendChild(toast);
  setTimeout(function () { toast.classList.add("is-leaving"); }, 4500);
  setTimeout(function () { toast.remove(); }, 5000);
}

// Aprovar / descartar / enviar nos cartões (data-card) sem recarregar a página:
// o cartão sai com uma animação e o aviso aparece no canto. Se algo der errado,
// a página é enviada do jeito normal (recarregando).
document.addEventListener("submit", function (event) {
  var form = event.target;
  if (!form.matches("[data-card] form[method=post]") || event.defaultPrevented) return;
  var card = form.closest("[data-card]");
  var button = event.submitter || form.querySelector("button[type=submit]");
  event.preventDefault();
  var body = new FormData(form);
  if (button && button.name) body.append(button.name, button.value);
  if (button) { button.disabled = true; button.dataset.label = button.textContent; button.textContent = "Enviando…"; }
  fetch(form.action, { method: "POST", body: body, credentials: "same-origin" })
    .then(function (response) {
      if (!response.ok) throw new Error("http " + response.status);
      return response.text();
    })
    .then(function (html) {
      var page = new DOMParser().parseFromString(html, "text/html");
      var flash = page.querySelector(".flash");
      var failed = flash && flash.classList.contains("flash-erro");
      if (failed) {
        showToast(flash.textContent.trim(), "erro");
        if (button) { button.disabled = false; button.textContent = button.dataset.label; }
        return;
      }
      showToast(flash ? flash.textContent.trim() : "Feito.", "ok");
      var list = card.parentElement;
      var section = card.closest("section");
      card.classList.add("is-leaving");
      setTimeout(function () {
        card.remove();
        var count = section && section.querySelector(".card-title .count");
        if (count && /^\d+$/.test(count.textContent.trim())) count.textContent = Math.max(0, +count.textContent - 1);
        if (list && !list.querySelector("[data-card]")) {
          var done = document.createElement("p");
          done.className = "all-done";
          done.textContent = "Tudo feito por aqui ✓";
          list.appendChild(done);
        }
      }, 350);
    })
    .catch(function () { form.submit(); });
});

// Filtros (formulários .hist-filters): aplicam sozinhos ao mudar uma opção;
// na busca, ao apertar Enter. O botão "Filtrar" deixa de ser necessário.
document.querySelectorAll("form.hist-filters[method=get]").forEach(function (form) {
  form.classList.add("is-auto");
  form.addEventListener("change", function (event) {
    if (event.target.matches("select, input[type=checkbox], input[type=radio], input[type=date], input[type=month]")) {
      form.requestSubmit ? form.requestSubmit() : form.submit();
    }
  });
});

// Visão geral: os números se atualizam sozinhos a cada minuto (sem F5).
// Só troca blocos marcados com data-auto e só quando a pessoa não está mexendo neles.
(function () {
  if (!document.querySelector("[data-auto]")) return;
  setInterval(function () {
    if (document.visibilityState !== "visible") return;
    fetch(location.pathname + location.search, { credentials: "same-origin" })
      .then(function (r) { return r.ok && !r.redirected ? r.text() : null; })
      .then(function (html) {
        if (!html) return;
        var page = new DOMParser().parseFromString(html, "text/html");
        document.querySelectorAll("[data-auto][id]").forEach(function (old) {
          // Não troca o que a pessoa abriu (filtro aberto, lista com "Ver mais" aberta).
          if (old.contains(document.activeElement) || old.querySelector('details[open], [data-show-more][aria-expanded="true"]')) return;
          var fresh = page.getElementById(old.id);
          if (fresh && fresh.innerHTML !== old.innerHTML) {
            old.replaceWith(fresh);
            if (window.htmx) window.htmx.process(fresh);
          }
        });
      })
      .catch(function () {});
  }, 60000);
})();

// Linhas agrupadas de tabela (ex.: Caixa previsto): clique abre e fecha os dias do grupo.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-toggle-rows]");
  if (!button) return;
  var open = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", open ? "true" : "false");
  button.textContent = button.textContent.replace(open ? "▸" : "▾", open ? "▾" : "▸");
  document.querySelectorAll('[data-row-group="' + button.dataset.toggleRows + '"]').forEach(function (row) { row.hidden = !open; });
});

// "Ver todas as N": mostra os itens escondidos da mesma lista (ex.: Respondidas hoje).
// Com data-less="texto", o botão vira "Mostrar menos" e esconde de novo (ex.: O que pede atenção).
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-show-more]");
  if (!button) return;
  var items = button.parentElement.querySelectorAll("[data-more]");
  if (!button.dataset.less) {
    items.forEach(function (item) { item.hidden = false; });
    button.remove();
    return;
  }
  var open = button.getAttribute("aria-expanded") !== "true";
  if (!button.dataset.moreLabel) button.dataset.moreLabel = button.textContent;
  items.forEach(function (item) { item.hidden = !open; });
  button.setAttribute("aria-expanded", open ? "true" : "false");
  button.textContent = open ? button.dataset.less : button.dataset.moreLabel;
});

// Escolha de colunas de uma tabela ([data-col-picker] + [data-col-table] com o mesmo nome).
// A escolha fica guardada neste navegador; sem localStorage, todas as colunas aparecem.
(function () {
  document.querySelectorAll("[data-col-picker]").forEach(function (picker) {
    var name = picker.dataset.colPicker;
    var table = document.querySelector('[data-col-table="' + name + '"]');
    var key = "colunas-" + name;
    var hidden = [];
    try { hidden = JSON.parse(localStorage.getItem(key) || "[]") || []; } catch (e) { hidden = []; }
    function apply() {
      if (!table) return;
      table.querySelectorAll("[data-col]").forEach(function (cell) {
        cell.hidden = hidden.indexOf(cell.dataset.col) !== -1;
      });
    }
    picker.querySelectorAll("input[type=checkbox]").forEach(function (box) {
      box.checked = hidden.indexOf(box.value) === -1;
      box.addEventListener("change", function () {
        hidden = hidden.filter(function (c) { return c !== box.value; });
        if (!box.checked) hidden.push(box.value);
        try { localStorage.setItem(key, JSON.stringify(hidden)); } catch (e) {}
        apply();
      });
    });
    apply();
  });
  // Fecha o menu de colunas ao clicar fora.
  document.addEventListener("click", function (event) {
    document.querySelectorAll("details.col-picker[open]").forEach(function (d) {
      if (!d.contains(event.target)) d.open = false;
    });
  });
})();

// Escolha de arquivo: mostra o nome escolhido e só libera o envio quando os obrigatórios estão escolhidos.
// Vale para formulários com uma ou mais caixas (.file-drop), cada uma com o seu [data-file-name].
document.querySelectorAll("[data-file-form]").forEach(function (form) {
  var submit = form.querySelector("[data-file-submit]");
  var inputs = Array.prototype.slice.call(form.querySelectorAll("[data-file-input]"));
  inputs.forEach(function (input) {
    var drop = input.closest(".file-drop");
    var name = drop && drop.querySelector("[data-file-name]");
    var empty = name ? name.textContent : "";
    input.addEventListener("change", function () {
      var file = input.files && input.files[0];
      if (name) name.textContent = file ? file.name : empty;
      if (drop) drop.classList.toggle("has-file", !!file);
      if (submit) submit.disabled = inputs.some(function (i) { return i.required && !(i.files && i.files[0]); });
    });
  });
});

// Tabelas longas: a barra de rolagem começa abaixo do cabeçalho fixo.
(function () {
  function measure() {
    document.querySelectorAll(".table-wrap.is-tall").forEach(function (wrap) {
      var head = wrap.querySelector("thead");
      if (head) wrap.style.setProperty("--thead-h", head.offsetHeight + "px");
    });
  }
  measure();
  window.addEventListener("resize", measure);
})();

// Números que "sobem" ao abrir a Visão geral ([data-countup]): de 0 até o valor, mantendo o formato
// (R$, %, milhar com ponto e centavos com vírgula). Só na primeira carga; sem animação se a pessoa pediu menos movimento.
(function () {
  var items = document.querySelectorAll("[data-countup]");
  if (!items.length || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) return;
  items.forEach(function (el) {
    var text = el.textContent.trim();
    var m = text.match(/-?[\d.]+(,\d+)?/);
    if (!m) return;
    var raw = m[0], decimals = m[1] ? m[1].length - 1 : 0;
    var target = parseFloat(raw.replace(/\./g, "").replace(",", "."));
    if (!isFinite(target) || target === 0) return;
    var before = text.slice(0, m.index), after = text.slice(m.index + raw.length);
    var fmt = function (v) {
      return before + v.toLocaleString("pt-BR", { minimumFractionDigits: decimals, maximumFractionDigits: decimals }) + after;
    };
    var start = null, duration = 700;
    function step(ts) {
      if (start === null) start = ts;
      var t = Math.min((ts - start) / duration, 1), eased = 1 - Math.pow(1 - t, 3);
      el.textContent = t < 1 ? fmt(target * eased) : text;
      if (t < 1) requestAnimationFrame(step);
    }
    el.textContent = fmt(0);
    requestAnimationFrame(step);
  });
})();

// Dica do gráfico de comparação da Visão geral: ao passar o mouse numa hora/dia, mostra uma linha
// guia e uma caixinha com o acumulado do período atual e do anterior. Delegado no documento porque
// o gráfico é trocado pelo HTMX (filtros e atualização automática).
(function () {
  function hide(plot) {
    plot.querySelector(".hour-tip").hidden = true;
    plot.querySelector(".hour-guide").hidden = true;
  }
  document.addEventListener("mouseover", function (ev) {
    var hit = ev.target.closest && ev.target.closest(".hour-hit");
    if (!hit) return;
    var plot = hit.closest("[data-hour-plot]");
    var tip = plot.querySelector(".hour-tip"), guide = plot.querySelector(".hour-guide");
    var box = plot.getBoundingClientRect(), r = hit.getBoundingClientRect();
    tip.textContent = "";
    var title = document.createElement("strong");
    title.textContent = hit.getAttribute("data-title");
    tip.appendChild(title);
    ["data-now", "data-before"].forEach(function (name, i) {
      var text = hit.getAttribute(name);
      if (!text) return;
      var line = document.createElement("span");
      line.className = i === 0 ? "tip-now" : "tip-before";
      line.textContent = text;
      tip.appendChild(line);
    });
    var x = r.right - box.left;
    guide.style.left = x + "px";
    guide.hidden = false;
    tip.hidden = false;
    // A caixinha fica à direita da linha; perto da borda, passa para a esquerda.
    var left = x + 12;
    if (left + tip.offsetWidth > box.width) left = x - 12 - tip.offsetWidth;
    tip.style.left = Math.max(0, left) + "px";
  });
  document.addEventListener("mouseout", function (ev) {
    var plot = ev.target.closest && ev.target.closest("[data-hour-plot]");
    if (plot && !(ev.relatedTarget && plot.contains(ev.relatedTarget) && ev.relatedTarget.closest(".hour-hit"))) hide(plot);
  });
})();

// Carregando: enquanto um filtro busca a parte nova da página (HTMX), a parte que vai ser trocada
// mostra formas cinzas no lugar dos números (sugestão 12, 04/12/2026). A atualização automática
// de fundo ([data-auto]) não usa isto, para a tela não "piscar" a cada minuto.
(function () {
  document.addEventListener("htmx:beforeRequest", function (ev) {
    var target = ev.detail && ev.detail.target;
    if (target && target.classList) target.classList.add("is-loading");
  });
  ["htmx:afterRequest", "htmx:responseError", "htmx:sendError"].forEach(function (name) {
    document.addEventListener(name, function (ev) {
      var target = ev.detail && ev.detail.target;
      if (target && target.classList) target.classList.remove("is-loading");
    });
  });
})();

// Listas de escolha com o visual do painel (pedido do dono, 04/12/2026, prévia 5): ao abrir um
// <select>, em vez da lista do Windows aparece uma janelinha escura. Listas de meses ("2026-12")
// viram um calendário de meses (meses fora da lista ficam apagados). O <select> continua no
// formulário: a escolha muda o valor dele e dispara "change" (filtros, HTMX e envio seguem iguais).
// No celular (toque) fica a lista do próprio aparelho.
(function () {
  if (window.matchMedia && window.matchMedia("(pointer: coarse)").matches) return;
  var MONTHS = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
  var MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;
  var pop = null, current = null;

  function usable(sel) {
    return sel && sel.tagName === "SELECT" && !sel.multiple && !(sel.size > 1) && !sel.disabled && !sel.hasAttribute("data-native");
  }
  function isMonthList(sel) {
    var n = 0;
    for (var i = 0; i < sel.options.length; i++) {
      var v = sel.options[i].value;
      if (v === "") continue;
      if (!MONTH_RE.test(v)) return false;
      n++;
    }
    return n >= 1;
  }
  function close(refocus) {
    if (!pop) return;
    pop.remove(); pop = null;
    if (current) { current.classList.remove("is-open"); if (refocus) current.focus(); }
    current = null;
  }
  function choose(sel, value) {
    var changed = sel.value !== value;
    sel.value = value;
    close(true);
    if (changed) {
      sel.dispatchEvent(new Event("input", { bubbles: true }));
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  function item(sel, opt, cls, text) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = cls + (opt.value === sel.value ? " is-selected" : "");
    b.setAttribute("role", "option");
    b.setAttribute("aria-selected", opt.value === sel.value ? "true" : "false");
    b.textContent = text;
    if (opt.disabled) b.disabled = true;
    b.addEventListener("click", function () { choose(sel, opt.value); });
    return b;
  }
  function buildList(sel) {
    var box = document.createElement("div");
    box.className = "pick-list";
    var group = null;
    Array.prototype.forEach.call(sel.options, function (opt) {
      var g = opt.parentElement.tagName === "OPTGROUP" ? opt.parentElement : null;
      if (g && g !== group) {
        var h = document.createElement("div");
        h.className = "pick-group"; h.textContent = g.label;
        box.appendChild(h);
      }
      group = g;
      if (!opt.hidden) box.appendChild(item(sel, opt, "pick-item", opt.textContent));
    });
    return box;
  }
  function buildMonths(sel) {
    var byKey = {}, years = [], extras = [];
    Array.prototype.forEach.call(sel.options, function (opt) {
      if (opt.value === "") { if (!opt.hidden) extras.push(opt); return; }
      byKey[opt.value] = opt;
      var y = +opt.value.slice(0, 4);
      if (years.indexOf(y) === -1) years.push(y);
    });
    years.sort();
    var year = MONTH_RE.test(sel.value) ? +sel.value.slice(0, 4) : years[years.length - 1];
    var box = document.createElement("div");
    box.className = "pick-months";
    var head = document.createElement("div");
    head.className = "pick-year";
    var prev = document.createElement("button"), next = document.createElement("button"), label = document.createElement("strong");
    prev.type = next.type = "button"; prev.className = next.className = "pick-arrow";
    prev.textContent = "‹"; next.textContent = "›";
    prev.setAttribute("aria-label", "Ano anterior"); next.setAttribute("aria-label", "Próximo ano");
    head.appendChild(prev); head.appendChild(label); head.appendChild(next);
    var grid = document.createElement("div");
    grid.className = "pick-grid";
    box.appendChild(head); box.appendChild(grid);
    function draw() {
      label.textContent = year;
      prev.disabled = year <= years[0];
      next.disabled = year >= years[years.length - 1];
      grid.innerHTML = "";
      for (var m = 1; m <= 12; m++) {
        var key = year + "-" + (m < 10 ? "0" : "") + m, opt = byKey[key];
        if (opt) {
          var b = item(sel, opt, "pick-month", MONTHS[m - 1]);
          b.title = opt.textContent;
          grid.appendChild(b);
        } else {
          var off = document.createElement("span");
          off.className = "pick-month is-off"; off.textContent = MONTHS[m - 1];
          grid.appendChild(off);
        }
      }
    }
    prev.addEventListener("click", function () { year--; draw(); var f = grid.querySelector("button"); if (f) f.focus(); });
    next.addEventListener("click", function () { year++; draw(); var f = grid.querySelector("button"); if (f) f.focus(); });
    draw();
    extras.forEach(function (opt) { box.appendChild(item(sel, opt, "pick-item pick-extra", opt.textContent)); });
    return box;
  }
  // Rola só a lista da janelinha (scrollIntoView rolaria a página e fecharia a janelinha).
  function reveal(el) {
    var list = el.closest(".pick-list");
    if (!list) return;
    if (el.offsetTop < list.scrollTop) list.scrollTop = el.offsetTop;
    else if (el.offsetTop + el.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = el.offsetTop + el.offsetHeight - list.clientHeight;
  }
  function place(sel) {
    var r = sel.getBoundingClientRect();
    pop.style.minWidth = r.width + "px";
    var h = pop.offsetHeight, w = pop.offsetWidth;
    var below = window.innerHeight - r.bottom;
    var top = (below < h + 12 && r.top > below) ? r.top - h - 6 : r.bottom + 6;
    var left = Math.min(r.left, window.innerWidth - w - 8);
    pop.style.top = Math.max(8, top) + "px";
    pop.style.left = Math.max(8, left) + "px";
  }
  function open(sel) {
    close(false);
    current = sel;
    pop = document.createElement("div");
    pop.className = "pick-pop";
    pop.setAttribute("role", "listbox");
    pop.appendChild(isMonthList(sel) ? buildMonths(sel) : buildList(sel));
    document.body.appendChild(pop);
    sel.classList.add("is-open");
    place(sel);
    var focus = pop.querySelector(".is-selected") || pop.querySelector("button:not([disabled]):not(.pick-arrow)");
    if (focus) { focus.focus({ preventScroll: true }); reveal(focus); }
  }

  document.addEventListener("mousedown", function (ev) {
    var sel = ev.target.closest && ev.target.closest("select");
    if (usable(sel) && ev.button === 0) {
      ev.preventDefault();
      if (current === sel) { close(true); return; }
      sel.focus();
      open(sel);
      return;
    }
    if (pop && !pop.contains(ev.target)) close(false);
  });
  document.addEventListener("keydown", function (ev) {
    var t = ev.target;
    if (!pop && usable(t) && (ev.key === " " || ev.key === "Enter" || (ev.altKey && ev.key === "ArrowDown"))) {
      ev.preventDefault(); open(t); return;
    }
    if (!pop || !pop.contains(t)) return;
    if (ev.key === "Escape") { ev.preventDefault(); close(true); return; }
    if (ev.key === "Tab") { close(true); ev.preventDefault(); return; }
    var items = Array.prototype.slice.call(pop.querySelectorAll("button:not([disabled]):not(.pick-arrow)"));
    var i = items.indexOf(t), grid = !!pop.querySelector(".pick-grid"), step = 0;
    if (ev.key === "ArrowDown") step = grid && t.classList.contains("pick-month") ? 4 : 1;
    else if (ev.key === "ArrowUp") step = grid && t.classList.contains("pick-month") ? -4 : -1;
    else if (ev.key === "ArrowRight" && grid) step = 1;
    else if (ev.key === "ArrowLeft" && grid) step = -1;
    else if (ev.key === "Home") { step = -i; }
    else if (ev.key === "End") { step = items.length - 1 - i; }
    if (step && i !== -1) {
      ev.preventDefault();
      var n = items[Math.max(0, Math.min(items.length - 1, i + step))];
      n.focus({ preventScroll: true }); reveal(n);
    }
  });
  window.addEventListener("resize", function () { close(false); });
  // Rolou a página: a janelinha acompanha a caixa; some só se a caixa sair da tela.
  document.addEventListener("scroll", function (ev) {
    if (!pop || pop.contains(ev.target)) return;
    var r = current.getBoundingClientRect();
    if (r.bottom < 0 || r.top > window.innerHeight) close(false);
    else place(current);
  }, true);
  document.addEventListener("htmx:beforeSwap", function () { close(false); });
})();

// Página do produto: clicar numa foto pequena mostra ela em tamanho grande.
document.addEventListener("click", function (ev) {
  var btn = ev.target.closest && ev.target.closest("[data-gallery-thumb]");
  if (!btn) return;
  var gallery = btn.closest(".product-gallery");
  var main = gallery && gallery.querySelector("[data-gallery-main]");
  if (!main) return;
  main.src = btn.getAttribute("data-gallery-thumb");
  gallery.querySelectorAll("[data-gallery-thumb]").forEach(function (b) {
    b.classList.toggle("is-active", b === btn);
    b.setAttribute("aria-pressed", b === btn ? "true" : "false");
  });
});

// "O que pede atenção hoje" → filtro (funil): marca as caixinhas e clica em "Aplicar" (ou em
// Mostrar tudo / Ocultar tudo). Salva no servidor (POST /avisos/filtro) e troca o quadro pelo novo,
// sem recarregar a página. Sem JavaScript, o formulário funciona do jeito normal.
(function () {
  function bind(root) {
    var form = root.querySelector("form[data-alert-filter]");
    if (!form) return;
    function save(extra, keepOpen) {
      var data = new FormData(form);
      if (extra) data.append("todos", extra);
      if (extra) form.querySelectorAll("input[name=tipo]").forEach(function (i) { i.checked = extra === "1"; });
      fetch(form.action, { method: "POST", body: data, credentials: "same-origin" })
        .then(function () { return fetch(location.pathname + location.search, { credentials: "same-origin" }); })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) {
          if (!html) return;
          var fresh = new DOMParser().parseFromString(html, "text/html").getElementById("atencao");
          var old = document.getElementById("atencao");
          if (!fresh || !old) return;
          var details = fresh.querySelector(".attention-filter");
          if (details) details.open = keepOpen;
          old.replaceWith(fresh);
          bind(fresh);
        })
        .catch(function () { form.submit(); });
    }
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var button = e.submitter;
      if (button && button.name === "todos") save(button.value, true);
      else save(null, false);
    });
  }
  var section = document.getElementById("atencao");
  if (section) bind(section);
  // Fecha o filtro ao clicar fora dele.
  document.addEventListener("click", function (e) {
    document.querySelectorAll(".attention-filter[open]").forEach(function (d) { if (!d.contains(e.target)) d.open = false; });
  });
})();

// Barras posicionadas pelo servidor (ex.: degraus do DRE): a CSP não aceita style="" no HTML,
// então a posição vem em data-left / data-width (em %) e é aplicada aqui.
(function () {
  document.querySelectorAll("[data-left][data-width]").forEach(function (el) {
    el.style.left = el.dataset.left + "%";
    el.style.width = el.dataset.width + "%";
  });
})();

// Link que abre um <details> da página (ex.: cartão "Adicionar pessoa" em Equipe).
(function () {
  document.querySelectorAll("a[data-abrir]").forEach(function (link) {
    link.addEventListener("click", function () {
      var target = document.getElementById(link.dataset.abrir);
      if (target && target.tagName === "DETAILS") target.open = true;
    });
  });
})();

// Visão geral (pedido do dono, 15/12/2026): a fileira Mais vendidos / Por marketplace / Meta desce
// até o pé da tela, deixando embaixo o mesmo espaço que há entre os quadros; "Este mês" fica para
// depois da rolagem. Só aumenta (nunca corta o conteúdo) e só em telas largas.
(function () {
  var grid = document.querySelector(".ov-grid");
  var row = document.getElementById("marketplaces");
  if (!grid || !row) return;
  function fit() {
    if (window.innerWidth <= 1100) { grid.style.removeProperty("--row3-h"); return; }
    var gap = parseFloat(getComputedStyle(grid).rowGap) || 18;
    var top = row.getBoundingClientRect().top + window.scrollY;
    var h = window.innerHeight - top - gap;
    if (h > 0) grid.style.setProperty("--row3-h", Math.floor(h) + "px");
  }
  fit();
  window.addEventListener("resize", fit);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(fit);
})();

/* Busca do topo: sugestões enquanto digita (pedido do dono, 17/12/2026).
   Pede /busca/sugestoes (só leitura) e monta a lista com textContent (sem HTML vindo do servidor).
   Setas sobem/descem, Enter abre a escolhida (ou a busca completa), Esc fecha. */
(function () {
  var form = document.querySelector(".top-search");
  if (!form) return;
  var input = form.querySelector("input[name=q]");
  var box = document.createElement("div");
  box.className = "top-suggest";
  box.id = "top-suggest";
  box.setAttribute("role", "listbox");
  box.hidden = true;
  form.appendChild(box);
  input.setAttribute("aria-controls", "top-suggest");
  input.setAttribute("aria-autocomplete", "list");
  var timer = null, seq = 0, active = -1;

  function links() { return box.querySelectorAll("a.top-suggest-item"); }
  function close() { box.hidden = true; active = -1; input.setAttribute("aria-expanded", "false"); }
  function mark(i) {
    var all = links();
    if (!all.length) return;
    active = (i + all.length) % all.length;
    all.forEach(function (a, n) { a.classList.toggle("is-active", n === active); a.setAttribute("aria-selected", n === active ? "true" : "false"); });
    all[active].scrollIntoView({ block: "nearest" });
  }
  function show(data, q) {
    box.textContent = "";
    active = -1;
    var group = null;
    (data.items || []).forEach(function (it) {
      if (it.group !== group) {
        group = it.group;
        var h = document.createElement("p");
        h.className = "top-suggest-group";
        h.textContent = group;
        box.appendChild(h);
      }
      var a = document.createElement("a");
      a.className = "top-suggest-item";
      a.href = it.href;
      a.setAttribute("role", "option");
      var t = document.createElement("span");
      t.className = "top-suggest-label";
      t.textContent = it.label;
      a.appendChild(t);
      if (it.sub) {
        var s = document.createElement("span");
        s.className = "top-suggest-sub";
        s.textContent = it.sub;
        a.appendChild(s);
      }
      box.appendChild(a);
    });
    if (!(data.items || []).length) {
      var empty = document.createElement("p");
      empty.className = "top-suggest-empty";
      empty.textContent = "Nada encontrado para \u201c" + q + "\u201d.";
      box.appendChild(empty);
    } else {
      var all = document.createElement("a");
      all.className = "top-suggest-item top-suggest-all";
      all.href = data.all;
      all.setAttribute("role", "option");
      all.textContent = "Ver todos os resultados \u2192";
      box.appendChild(all);
    }
    box.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }
  function ask() {
    var q = input.value.trim();
    if (q.length < 2) { close(); return; }
    var mine = ++seq;
    fetch("/busca/sugestoes?q=" + encodeURIComponent(q), { headers: { "Accept": "application/json" }, credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) { if (data && mine === seq && document.activeElement === input) show(data, q); })
      .catch(function () {});
  }
  input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(ask, 220); });
  input.addEventListener("focus", function () { if (input.value.trim().length >= 2) ask(); });
  input.addEventListener("keydown", function (e) {
    if (box.hidden) return;
    if (e.key === "ArrowDown") { e.preventDefault(); mark(active + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); mark(active - 1); }
    else if (e.key === "Escape") { close(); }
    else if (e.key === "Enter" && active >= 0) { e.preventDefault(); window.location.href = links()[active].href; }
  });
  document.addEventListener("click", function (e) { if (!form.contains(e.target)) close(); });
})();

/* Escolha de cores (17/12/2026): a janelinha fecha ao clicar fora ou com Esc. */
document.addEventListener("click", function (e) {
  document.querySelectorAll("details.theme-pick[open]").forEach(function (d) { if (!d.contains(e.target)) d.removeAttribute("open"); });
});
document.addEventListener("keydown", function (e) {
  if (e.key === "Escape") document.querySelectorAll("details.theme-pick[open]").forEach(function (d) { d.removeAttribute("open"); });
});

// Busca do topo com a mesma largura do nome da loja (18/12/2026).
(function () {
  var chip = document.querySelector(".topbar-user .store-chip");
  var form = document.querySelector(".top-search");
  if (!chip || !form) return;
  var w = Math.round(chip.getBoundingClientRect().width);
  if (w > 0) form.style.setProperty("--search-w", w + "px");
})();

/* Meta do mês: "Mudar a meta" troca o valor da meta pelo campo, no mesmo lugar (pedido do dono, 18/12/2026). */
(function () {
  function toggle(part, editing) {
    var target = part.querySelector(".goal-target");
    var form = part.querySelector(".goal-inline-form");
    var btn = part.querySelector("[data-goal-edit]");
    if (!target || !form) return;
    target.hidden = editing;
    form.hidden = !editing;
    if (btn) btn.classList.toggle("is-hidden", editing);  // some sem mexer a linha
    if (editing) {
      var input = form.querySelector("input[name=meta]");
      if (input) { input.focus(); input.select(); }
    }
  }
  document.addEventListener("click", function (event) {
    var edit = event.target.closest("[data-goal-edit]");
    if (edit) { toggle(edit.closest(".goal-part"), true); return; }
    var cancel = event.target.closest("[data-goal-cancel]");
    if (cancel) toggle(cancel.closest(".goal-part"), false);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    var form = event.target.closest && event.target.closest(".goal-inline-form");
    if (form) toggle(form.closest(".goal-part"), false);
  });
})();
