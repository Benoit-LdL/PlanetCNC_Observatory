// Settings > Telegram (the bot, the chat, which messages are sent) and the timelapse.
import { ask } from './dialog.js';
import { fillChoices, fmtEvery, getAnchor, notTyping, onRender, redraw, secretPlaceholder, setAnchor, setHint, setMessage, settingsLoad, settingsSave } from './settings-core.js';
import { $, esc } from './util.js';
import { postJson } from './msg.js';

// The words of the progress and time lists (their values come from the server when it sends them, else from settings.html)
const progressLabel = (n) => n === 0 ? 'Not by percentage' : n === 50 ? 'At 50 %' : `Every ${n} %`;
const minutesLabel = (n) => n === 0 ? 'Not by time' : fmtEvery(n * 60);

onRender((d) => {
  const t = d.telegram;
  if (t) {
    // Don't overwrite what is being typed (as in the other forms: MQTT, air quality).
    if (notTyping('tgForm')) {
      $('tgToken').value = '';
      $('tgChat').value = '';   // shown in the status line below, like the bot
    }
    $('tgToken').placeholder = secretPlaceholder(t.token_set, '123456:ABC-…');
    $('tgChat').placeholder = secretPlaceholder(t.chat, 'chat id');
    $('tgClearBtn').hidden = !t.token_set;
    $('tgChats').innerHTML = t.chats.map((c) =>
      `<li><span>${esc(c.name)}</span><code>${esc(c.id)}</code>` +
      (c.id === t.chat ? '<b>in use</b>' : `<button class="vbtn" type="button" data-chat="${esc(c.id)}" aria-label="Use chat ${esc(c.name)}">Use</button>`) +
      '</li>').join('');
    const status = !t.token_set ? [`Off: no bot token.${t.chat ? ` Chat ${t.chat} saved.` : ''}`, '']
      : t.error ? [`Not connected: ${t.error}.`, 'err']
      : !t.bot ? ['Connecting to Telegram…', '']
      : !t.chat ? [`Connected as @${t.bot}. Send /start to it in Telegram, then press Refresh and choose your chat.`, '']
      : [`Connected as @${t.bot}; messages go to chat ${t.chat}.`, 'ok'];
    setHint('tgStatus', ...status);
    $('tgTestBtn').disabled = !(t.token_set && t.chat);
    $('tgTestBtn').title = !t.token_set ? 'Save a bot token first' : !t.chat ? 'Choose a chat first' : 'Send a test message to the chat';
  }
  fillChoices('tgProgress', d.choices?.notify_progress, progressLabel);
  fillChoices('tgMinutes', d.choices?.notify_minutes, minutesLabel);
  fillChoices('tlInterval', d.choices?.timelapse_interval, fmtEvery);
  renderTgEvents(d.notify_events || []);
  $('tlGroup').hidden = !d.has_camera;
  $('tgPhotos').disabled = !d.has_camera;
  $('tlInterval').disabled = !d.timelapse;
});

// Saved together with Save, like the other forms (MQTT, air quality)
$('tgForm').addEventListener('submit', (e) => {
  e.preventDefault();
  // An empty field keeps what is saved (Remove bot forgets both; Use picks another chat)
  const changes = {};
  const token = $('tgToken').value.trim(), chat = $('tgChat').value.trim();
  if (token) changes.telegram_token = token;
  if (chat) changes.telegram_chat = chat;
  if (!token && !chat) { setMessage('Nothing to save: paste a new token or chat id first.'); return; }
  document.activeElement?.blur();
  settingsSave(changes, false);
});
$('tgClearBtn').addEventListener('click', async () => {
  if (await ask({ title: 'Remove the bot?', text: 'The bot token and the chat are forgotten: no more Telegram messages or timelapses.', ok: 'Remove', danger: true })) {
    settingsSave({ telegram_token: '', telegram_chat: '' });
  }
});
$('tgChats').addEventListener('click', (e) => {
  const id = e.target.closest('[data-chat]')?.dataset.chat;
  if (id) settingsSave({ telegram_chat: id });
});
$('tgRefreshBtn').addEventListener('click', async () => {
  const at = getAnchor();
  const d = await settingsLoad();
  const n = d?.telegram?.chats?.length;
  if (n !== undefined) setMessage(n ? `${n} chat${n === 1 ? '' : 's'} wrote to the bot.` : 'No chat wrote to the bot yet: send it /start in Telegram.', n ? 'ok' : '', at);
});
$('tgTestBtn').addEventListener('click', async () => {
  const at = getAnchor();
  $('tgTestBtn').disabled = true;
  setMessage('Sending…', '', at);
  const res = await postJson('/api/telegram/test');
  setMessage(res.message || (res.ok ? 'Sent.' : 'Failed.'), res.ok ? 'ok' : 'err', at);
  $('tgTestBtn').disabled = false;
});

/** Settings > Telegram > Messages: per kind of message, whether it is sent and whether silently. */
function renderTgEvents(events) {
  redraw($('tgEvents'), () => {
    $('tgEvents').innerHTML = '<div class="tg-ev head" role="row"><span role="columnheader">Messages</span>'
      + '<span role="columnheader">Send</span><span role="columnheader">Silent</span></div>'
      + events.map((e) => `<div class="tg-ev" role="row"><span role="cell">${esc(e.label)}</span>`
        + `<span role="cell"><input type="checkbox" data-kind="${esc(e.kind)}" data-field="send" aria-label="Send: ${esc(e.label)}"${e.send ? ' checked' : ''}></span>`
        + `<span role="cell"><input type="checkbox" data-kind="${esc(e.kind)}" data-field="silent" aria-label="Silent: ${esc(e.label)}"${e.silent ? ' checked' : ''}${e.send ? '' : ' disabled'}></span></div>`).join('');
  });
}
$('tgEvents').addEventListener('change', (e) => {
  const box = e.target.closest('input[data-kind]');
  if (!box) return;
  const { kind, field } = box.dataset;
  if (field === 'send') $('tgEvents').querySelector(`input[data-kind="${kind}"][data-field="silent"]`).disabled = !box.checked;
  setAnchor($('tgEvents'));   // the list is drawn again: the message goes below it
  settingsSave({ notify_events: { [kind]: { [field]: box.checked } } });
});
