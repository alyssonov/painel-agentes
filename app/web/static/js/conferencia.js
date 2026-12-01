// Conferência de embalagem com leitor de código de barras (tela /envios/conferir).
// O leitor funciona como teclado: digita o código e aperta Enter.
(function () {
  var root = document.querySelector("[data-conferencia]");
  if (!root) return;
  var input = root.querySelector("[data-pk-input]");
  var msg = root.querySelector("[data-pk-msg]");
  var label = root.querySelector("[data-pk-instrucao]");
  var box = root.querySelector("[data-pk-pedido]");
  var title = root.querySelector("[data-pk-titulo]");
  var list = root.querySelector("[data-pk-linhas]");
  var learn = root.querySelector("[data-pk-ensinar]");
  var options = root.querySelector("[data-pk-opcoes]");
  var codeSpan = root.querySelector("[data-pk-codigo]");
  var noPerm = root.querySelector("[data-pk-sem-permissao]");
  var done = root.querySelector("[data-pk-pronto]");
  var already = root.querySelector("[data-pk-ja]");
  var canLearn = root.dataset.podeEnsinar === "1";
  var csrf = (JSON.parse(document.body.getAttribute("hx-headers") || "{}"))["X-CSRF-Token"] || "";
  var order = null, wrong = 0, pendingCode = null, audio = null;

  function compact(text) {
    return String(text || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]/g, "");
  }
  function sound(ok) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      var notes = ok ? [880] : [220, 180];
      notes.forEach(function (f, i) {
        var o = audio.createOscillator(), g = audio.createGain(), t = audio.currentTime + i * 0.2;
        o.type = ok ? "sine" : "square"; o.frequency.value = f;
        g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(ok ? 0.25 : 0.15, t + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t + (ok ? 0.12 : 0.18));
        o.connect(g); g.connect(audio.destination); o.start(t); o.stop(t + 0.2);
      });
    } catch (e) {}
  }
  function say(text, kind) {
    msg.textContent = text;
    msg.className = "pk-msg" + (kind ? " is-" + kind : "");
  }
  function render() {
    list.innerHTML = "";
    order.linhas.forEach(function (l) {
      var li = document.createElement("li");
      li.className = "pk-line" + (l.lidos >= l.qtd ? " is-ok" : "") + (l.lidos > l.qtd ? " is-over" : "");
      var name = document.createElement("span"); name.className = "pk-name";
      name.textContent = l.nome;
      var sku = document.createElement("span"); sku.className = "pk-sku"; sku.textContent = l.sku;
      var count = document.createElement("span"); count.className = "pk-count";
      count.textContent = l.lidos + " / " + l.qtd;
      li.appendChild(name); li.appendChild(sku); li.appendChild(count);
      list.appendChild(li);
    });
    var complete = order.linhas.every(function (l) { return l.lidos === l.qtd; });
    done.hidden = !complete;
    if (complete && !order.registrado) {
      order.registrado = true;
      sound(true); setTimeout(function () { sound(true); }, 180);
      say("Tudo certo! Pode fechar a caixa.", "ok");
      label.textContent = "1. Bipe a etiqueta do próximo pedido";
      fetch("/envios/conferir/ok", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ pedido_id: order.pedido_id, itens: order.linhas.length, errados: wrong }) });
    }
  }
  function loadOrder(code) {
    fetch("/envios/conferir/pedido?codigo=" + encodeURIComponent(code), { credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
      .then(function (res) {
        if (!res.ok) { sound(false); say(res.data.erro || "Pedido não encontrado.", "erro"); return; }
        order = res.data; wrong = 0; pendingCode = null; learn.hidden = true;
        order.linhas.forEach(function (l) { l.lidos = 0; });
        title.textContent = order.canal + " · pedido " + order.numero;
        already.hidden = !order.ja_conferido;
        already.textContent = order.ja_conferido ? "Atenção: este pedido já foi conferido antes." : "";
        box.hidden = false;
        label.textContent = "2. Bipe cada produto";
        sound(true); say("Pedido encontrado. Bipe os produtos.", "info");
        render();
      })
      .catch(function () { say("Sem conexão com o painel. Tente de novo.", "erro"); });
  }
  function scanProduct(code) {
    var c = compact(code);
    var line = order.linhas.filter(function (l) { return l.sku_c === c || l.codigos.indexOf(c) >= 0; })[0];
    if (!line) {
      // talvez seja a etiqueta de outro pedido
      if (order.linhas.every(function (l) { return l.lidos === l.qtd; })) { loadOrder(code); return; }
      wrong++; sound(false);
      say("Este produto não é deste pedido (ou o código ainda não é conhecido).", "erro");
      pendingCode = code; codeSpan.textContent = code; learn.hidden = false;
      noPerm.hidden = canLearn; options.innerHTML = "";
      if (canLearn) {
        order.linhas.filter(function (l) { return l.produto_id && l.lidos < l.qtd; }).forEach(function (l) {
          var b = document.createElement("button"); b.type = "button"; b.className = "btn btn-secondary btn-sm";
          b.textContent = l.nome; b.addEventListener("click", function () { teach(l); });
          options.appendChild(b);
        });
      }
      return;
    }
    learn.hidden = true;
    line.lidos++;
    if (line.lidos > line.qtd) { wrong++; sound(false); say("Passou da quantidade: " + line.nome + " (" + line.qtd + ").", "erro"); }
    else { sound(true); say(line.nome + " ✓", "ok"); }
    render();
  }
  function teach(line) {
    fetch("/envios/conferir/codigo", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ produto_id: line.produto_id, codigo: pendingCode }) })
      .then(function (r) {
        if (!r.ok) { say("Não foi possível guardar o código.", "erro"); return; }
        line.codigos.push(compact(pendingCode));
        learn.hidden = true; wrong = Math.max(0, wrong - 1);
        line.lidos++; sound(true); say("Código guardado: " + line.nome + " ✓", "ok"); render();
        input.focus();
      });
  }
  input.addEventListener("keydown", function (e) {
    if (e.key !== "Enter") return;
    e.preventDefault();
    var code = input.value.trim();
    input.value = "";
    if (!code) return;
    if (!order || order.linhas.every(function (l) { return l.lidos === l.qtd; }) && order.registrado) {
      if (!order || compact(code) !== compact(order.numero)) { loadOrder(code); return; }
    }
    scanProduct(code);
  });
  root.querySelector("[data-pk-novo]").addEventListener("click", function () {
    order = null; box.hidden = true; label.textContent = "1. Bipe a etiqueta do pedido"; say("", ""); input.focus();
  });
  // Mantém o foco na caixa: o leitor sempre "digita" no lugar certo.
  document.addEventListener("click", function (e) {
    if (!e.target.closest("button, a, input, select, textarea")) input.focus();
  });
})();
