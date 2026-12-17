// ─── ANetDarkForces: HUD, menus, screens ─────────────────────────────────

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function renderHud(runtime) {
  const p = runtime.state.player;
  document.getElementById('hudHp').textContent = Math.max(0, Math.round(p.hp));
  document.getElementById('hudArmor').textContent = Math.round(p.armor);
  document.getElementById('hudHpBar').style.width = `${Math.max(0, p.hp / p.maxHp) * 100}%`;
  document.getElementById('hudArmorBar').style.width = `${Math.max(0, p.armor / p.maxArmor) * 100}%`;

  const w = WEAPONS[p.currentWeapon];
  document.getElementById('hudWeaponName').textContent = gameLabel(w.name);
  document.getElementById('hudAmmo').textContent = w.ammoType ? (p.ammo[w.ammoType] || 0) : '∞';

  document.getElementById('hudLevel').textContent = p.level;
  const nextXp = XP_PER_LEVEL[p.level] ?? null;
  const prevXp = XP_PER_LEVEL[p.level - 1] ?? 0;
  const xpPct = nextXp ? Math.min(100, ((p.xp - prevXp) / (nextXp - prevXp)) * 100) : 100;
  document.getElementById('hudXpBar').style.width = `${xpPct}%`;
  document.getElementById('hudParts').textContent = p.parts;
  document.getElementById('hudLevelName').textContent = gameLabel(runtime.level.name);
}

const WEAPON_ABBR = { solder: 'SLD', multitool: 'MTL', packetspray: 'PKT', static: 'SHG', debugger: 'DBG', emp: 'EMP', overclock: 'OVC' };

// Quick-select bar -- one slot per WEAPON_ORDER entry, greyed out until
// found, highlighted on whichever is currently equipped. Rebuilt from
// scratch each call (7 small elements, cheap enough to not bother
// diffing) so scroll-wheel/number-key/Q-E switching all stay in sync
// without three separate update paths.
function renderWeaponBar(runtime) {
  const el = document.getElementById('weaponBar');
  if (!el) return;
  const p = runtime.state.player;
  el.innerHTML = WEAPON_ORDER.map((key, i) => {
    const owned = p.weapons.includes(key);
    const active = key === p.currentWeapon;
    const cls = ['weapon-slot'];
    if (!owned) cls.push('locked');
    if (active) cls.push('active');
    const abbr = WEAPON_ABBR[key] || key.slice(0, 3).toUpperCase();
    return `<div class="${cls.join(' ')}"><span class="weapon-slot-num">${i + 1}</span><span class="weapon-slot-abbr">${abbr}</span></div>`;
  }).join('');
}

function renderDamageFlash(runtime) {
  const el = document.getElementById('damageFlash');
  if (runtime.hurtFlashTimer > 0) {
    el.style.opacity = Math.min(0.55, runtime.hurtFlashTimer * 3);
  } else {
    el.style.opacity = 0;
  }
}

function addLogEntry(runtime, msg, kind = 'info') {
  runtime.log.unshift({ msg, kind });
  if (runtime.log.length > 20) runtime.log.length = 20;
  showToast(msg, kind);
  renderKillFeed(runtime);
}

function renderKillFeed(runtime) {
  const el = document.getElementById('killFeed');
  el.innerHTML = runtime.log.slice(0, 5).map(e =>
    `<div class="feed-${e.kind}">${escapeHtml(e.msg)}</div>`
  ).join('');
}

function showToast(msg, kind) {
  const sfxByKind = { milestone: sfxLevelUp, warning: sfxHurt, harvest: sfxPickup, info: null };
  const fn = sfxByKind[kind];
  if (fn) fn();
  const el = document.getElementById('toasts');
  if (!el) return;
  const div = document.createElement('div');
  div.className = `adf-toast adf-toast-${kind}`;
  div.textContent = msg;
  el.appendChild(div);
  requestAnimationFrame(() => div.classList.add('show'));
  setTimeout(() => { div.classList.remove('show'); setTimeout(() => div.remove(), 400); }, 3200);
}

// ── Screens ──
function showScreen(id) {
  document.querySelectorAll('.adf-screen').forEach(s => s.classList.add('hidden'));
  const el = document.getElementById(id);
  if (el) el.classList.remove('hidden');
}
function hideScreens() {
  document.querySelectorAll('.adf-screen').forEach(s => s.classList.add('hidden'));
}

function renderLevelIntro(level, levelNum, totalLevels) {
  document.getElementById('introTitle').textContent = gameText('sector_intro', {
    sector: levelNum, total: totalLevels, name: gameLabel(level.name)
  });
  document.getElementById('introText').textContent = gameLabel(level.intro);
  showScreen('screenIntro');
}

function renderLevelComplete(runtime, levelNum, totalLevels) {
  const p = runtime.state.player;
  const secrets = getSecretsProgress(runtime.level);
  document.getElementById('completeTitle').textContent = gameText('sector_cleared', {
    name: gameLabel(runtime.level.name)
  });
  renderStats('completeStats', [
    gameText('sector_parts', { parts: runtime.partsThisLevel }),
    gameText('sector_stats', { level: p.level, parts: p.parts }),
    gameText('sector_secrets', secrets),
  ]);
  document.getElementById('completeNextLabel').textContent = gameText(levelNum >= totalLevels ? 'finish' : 'next_sector');
  showScreen('screenComplete');
}

function renderGameComplete(runtime) {
  const p = runtime.state.player;
  renderStats('victoryStats', [
    gameText('victory'),
    gameText('final_level', { level: p.level }),
    gameText('final_parts', { parts: p.parts }),
    gameText('final_kills', { kills: runtime.state.kills }),
  ]);
  showScreen('screenVictory');
}

function renderDeathScreen(runtime) {
  renderStats('deathStats', [gameText('death', { name: gameLabel(runtime.level.name) })]);
  showScreen('screenDeath');
}

function renderStats(id, lines) {
  document.getElementById(id).innerHTML = lines.map(line => `<p>${escapeHtml(line)}</p>`).join('');
}

// Shared by the pause menu (pick-a-slot-for-save/load) and the title
// screen (pick-a-slot-to-start/continue) -- same 3-slot layout, different
// click behavior supplied by the caller.
function renderSlotPicker(containerId, currentSlot, onSelect) {
  const el = document.getElementById(containerId);
  if (!el) return;
  let html = '';
  for (let slot = 1; slot <= SAVE_SLOTS; slot++) {
    const summary = getSaveSummary(slot);
    const sub = summary ? gameText('slot_info', {
      name: gameLabel(summary.levelName), level: summary.playerLevel
    }) : gameText('empty_slot');
    html += `<button class="adf-slot-btn ${slot === currentSlot ? 'active' : ''}" data-slot="${slot}">
               <span>${escapeHtml(gameText('slot', { slot }))}</span><span class="adf-slot-sub">${escapeHtml(sub)}</span>
             </button>`;
  }
  el.innerHTML = html;
  el.querySelectorAll('.adf-slot-btn').forEach(btn => {
    btn.addEventListener('click', () => onSelect(parseInt(btn.dataset.slot, 10)));
  });
}

// Backpack laptop (Tab) -- a plain-text field-terminal report rather than
// styled HTML rows, both because it's cheap/robust and because a raw
// monospace readout is exactly the right "Hackers"-movie/BBS-terminal
// register for this project.
function renderLaptopScreen(runtime) {
  const p = runtime.state.player;
  const nextXp = XP_PER_LEVEL[p.level] ?? null;
  const el = document.getElementById('laptopBody');
  if (!el) return;
  const weaponRows = WEAPON_ORDER.filter(k => p.weapons.includes(k)).map(k => {
    const w = WEAPONS[k];
    const ammo = w.ammoType ? String(p.ammo[w.ammoType] || 0) : gameText('inf');
    const marker = k === w.key && k === p.currentWeapon ? '>' : ' ';
    return `${marker} ${gameLabel(w.name).padEnd(24, '.')} ${ammo}`;
  }).join('\n');
  const secrets = getSecretsProgress(runtime.level);
  el.textContent = gameText('laptop', {
    name: gameLabel(runtime.level.name), level: p.level,
    xp: p.xp + (nextXp !== null ? '/' + nextXp : gameText('max')),
    hp: Math.max(0, Math.round(p.hp)), maxHp: p.maxHp,
    armor: Math.round(p.armor), maxArmor: p.maxArmor,
    parts: p.parts, partsTotal: runtime.state.partsTotal,
    kills: runtime.state.kills, deaths: runtime.state.deaths,
    found: secrets.found, total: secrets.total,
    cards: p.keys.length ? p.keys.map(k => gameLabel(k.toUpperCase())).join(', ') : gameText('no_cards'),
    weapons: weaponRows,
  });
}

function renderPauseMenu(runtime) {
  renderSlotPicker('pauseSlotPicker', runtime.currentSlot, slot => {
    runtime.currentSlot = slot;
    renderPauseMenu(runtime);
  });
}

function renderTitleScreen(activeSlot, onPickSlot) {
  renderSlotPicker('titleSlotPicker', activeSlot, onPickSlot);
  showScreen('screenTitle');
}
