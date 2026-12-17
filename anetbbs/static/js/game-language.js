const gameLanguage = JSON.parse(document.getElementById('gameLanguage').textContent);

function gameText(key, values = {}) {
  return gameLanguage.messages[key].replace(/\{(\w+)\}/g, (placeholder, name) =>
    Object.hasOwn(values, name) ? values[name] : placeholder
  );
}

function gameLabel(source) {
  return Object.hasOwn(gameLanguage.labels, source) ? gameLanguage.labels[source] : source;
}
