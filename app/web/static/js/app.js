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
    tip = tip || document.getElementById("chart-tip");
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

// Busca única do topo: Ctrl+K (ou Cmd+K, ou "/") abre; Esc fecha; setas andam pelos resultados.
document.addEventListener("keydown", function (event) {
  var box = document.querySelector("[data-busca-global]");
  if (!box) return;
  var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement && document.activeElement.tagName);
  if (((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") || (event.key === "/" && !typing)) {
    event.preventDefault();
    box.focus();
    box.select();
    return;
  }
  var panel = document.getElementById("gs-resultados");
  if (!panel) return;
  if (event.key === "Escape" && panel.contains(document.activeElement) || (event.key === "Escape" && document.activeElement === box)) {
    panel.innerHTML = "";
    box.blur();
    return;
  }
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  var hits = Array.prototype.slice.call(panel.querySelectorAll("a"));
  if (!hits.length || (document.activeElement !== box && !panel.contains(document.activeElement))) return;
  event.preventDefault();
  var at = hits.indexOf(document.activeElement);
  var next = event.key === "ArrowDown" ? at + 1 : at - 1;
  if (next < 0) { box.focus(); return; }
  hits[Math.min(next, hits.length - 1)].focus();
});
// Clicar fora fecha a lista de resultados.
document.addEventListener("click", function (event) {
  var panel = document.getElementById("gs-resultados");
  if (panel && !event.target.closest(".gs")) panel.innerHTML = "";
});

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

// Avisos com som (sino no topo): pergunta nova, venda nova e problema urgente.
// Ligado/desligado fica guardado neste navegador. Várias abas abertas: só uma consulta por minuto.
(function () {
  var bell = document.querySelector("[data-avisos]");
  var box = document.querySelector("[data-toasts]");
  if (!bell || !box) return;
  var KEY_ON = "gda_avisos", KEY_SINCE = "gda_avisos_desde", KEY_LAST = "gda_avisos_ultima";
  var audio = null;
  function store(k, v) { try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (e) {} }
  function read(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function isOn() { return read(KEY_ON) === "1"; }
  function paint() {
    var on = isOn();
    bell.classList.toggle("is-on", on);
    bell.setAttribute("aria-pressed", on ? "true" : "false");
    bell.title = on ? "Avisos com som ligados (clique para desligar)" : "Ligar avisos com som";
  }
  function beep(urgent) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      var notes = urgent ? [880, 660, 880] : [660, 880];
      notes.forEach(function (freq, i) {
        var osc = audio.createOscillator(), gain = audio.createGain();
        osc.frequency.value = freq; osc.type = "sine";
        gain.gain.setValueAtTime(0.0001, audio.currentTime + i * 0.18);
        gain.gain.exponentialRampToValueAtTime(0.25, audio.currentTime + i * 0.18 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, audio.currentTime + i * 0.18 + 0.16);
        osc.connect(gain); gain.connect(audio.destination);
        osc.start(audio.currentTime + i * 0.18); osc.stop(audio.currentTime + i * 0.18 + 0.17);
      });
    } catch (e) {}
  }
  function toast(item) {
    var a = document.createElement("a");
    a.className = "toast toast-" + item.tipo;
    a.href = item.url;
    a.textContent = item.titulo;
    box.appendChild(a);
    setTimeout(function () { a.remove(); }, 15000);
    if (document.hidden && window.Notification && Notification.permission === "granted") {
      try {
        var n = new Notification("Gerente do Ano", { body: item.titulo, tag: "gda-" + item.tipo, icon: "/static/img/favicon-64.png" });
        n.onclick = function () { window.focus(); window.location.href = item.url; };
      } catch (e) {}
    }
  }
  function poll() {
    if (!isOn()) return;
    var last = parseInt(read(KEY_LAST) || "0", 10);
    if (Date.now() - last < 50000) return; // outra aba consultou há pouco
    store(KEY_LAST, String(Date.now()));
    var since = read(KEY_SINCE) || "";
    fetch("/avisos/novidades?desde=" + encodeURIComponent(since), { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        store(KEY_SINCE, data.agora);
        if (!data.itens.length) return;
        data.itens.forEach(toast);
        beep(data.itens.some(function (i) { return i.tipo === "urgente"; }));
      })
      .catch(function () {});
  }
  bell.addEventListener("click", function () {
    if (isOn()) { store(KEY_ON, null); store(KEY_SINCE, null); paint(); return; }
    store(KEY_ON, "1"); store(KEY_SINCE, null); store(KEY_LAST, "0");
    if (window.Notification && Notification.permission === "default") { try { Notification.requestPermission(); } catch (e) {} }
    beep(false); // o clique libera o som no navegador; serve também de teste
    toast({ tipo: "info", titulo: "Avisos com som ligados neste navegador.", url: "#" });
    paint();
    poll();
  });
  paint();
  if (isOn()) { store(KEY_LAST, "0"); poll(); }
  setInterval(poll, 60000);
})();
