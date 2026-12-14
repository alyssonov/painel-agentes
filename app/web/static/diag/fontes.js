// Página de teste temporária: carrega cada fonte dos números e diz se o navegador aceitou.
(async () => {
  const out = [navigator.userAgent];
  for (const w of [400, 500, 600, 700, 800]) {
    try {
      const f = new FontFace("Teste" + w, "url(/static/fonts/numeros-t" + w + ".woff2)");
      await f.load();
      out.push("numeros-t" + w + ": ACEITA");
    } catch (e) {
      out.push("numeros-t" + w + ": RECUSADA (" + e + ")");
    }
  }
  try {
    const f = new FontFace("TesteWS", "url(/static/fonts/work-sans-latin.woff2)");
    await f.load(); out.push("work-sans: ACEITA");
  } catch (e) { out.push("work-sans: RECUSADA (" + e + ")"); }
  await document.fonts.ready;
  out.push("Numeros 700 em uso: " + document.fonts.check("700 20px Numeros", "3"));
  const css = [...document.fonts].filter(f => f.family.includes("Numeros")).map(f => f.weight + "=" + f.status);
  out.push("Faces Numeros: " + (css.join(", ") || "nenhuma (CSS antigo?)"));
  document.getElementById("res").textContent = out.join("\n");
})();
