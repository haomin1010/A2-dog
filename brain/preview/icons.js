// Small, self-contained line icons so file:// works with no network or installed fonts.
const $ = id => document.getElementById(id);
const all = q => [...document.querySelectorAll(q)];
const paths = {
  grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  map:'M2.5 5 9 2.5 15 5l6.5-2v16L15 21.5 9 19l-6.5 2z M9 2.5V19 M15 5v16.5',
  list:'M8 5h13M8 12h13M8 19h13 M3 5h.5 M3 12h.5 M3 19h.5',
  flask:'M9 3h6 M10 3v6L4 19a1.4 1.4 0 0 0 1.2 2h13.6a1.4 1.4 0 0 0 1.2-2L14 9V3 M7.5 13h9',
  expand:'M9 3H3v6 M15 3h6v6 M3 15v6h6 M15 21h6v-6',
  shrink:'M3 9h6V3 M21 9h-6V3 M3 15h6v6 M21 15h-6v6',
  settings:'M10 2h4l.7 2.5 2.2 1.3 2.5-.6 2 3.5-1.8 1.9v2.8l1.8 1.9-2 3.5-2.5-.6-2.2 1.3L14 22h-4l-.7-2.5-2.2-1.3-2.5.6-2-3.5 1.8-1.9v-2.8L2.6 8.7l2-3.5 2.5.6 2.2-1.3Z M15.3 12a3.3 3.3 0 1 1-6.6 0 3.3 3.3 0 1 1 6.6 0',
  octagon:'M8 2h8l6 6v8l-6 6H8l-6-6V8Z M9 9h6v6H9Z',
  pin:'M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 0 1 16 0 M15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  layers:'M2 7l10-5 10 5-10 5Z M2 12l10 5 10-5 M2 17l10 5 10-5',
  camera:'M3 6.5h4L9 3.8h6l2 2.7h4a1.7 1.7 0 0 1 1.7 1.7v10A1.7 1.7 0 0 1 21 20H3a1.7 1.7 0 0 1-1.7-1.7v-10A1.7 1.7 0 0 1 3 6.5 M16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  maximize:'M14 3h7v7 M21 3l-7.5 7.5 M3 14v7h7 M3 21l7.5-7.5',
  minimize:'M21 10h-7V3 M14 10l7.5-7.5 M10 21v-7H3 M10 14l-7.5 7.5',
  battery:'M3 6.5h14q1.5 0 1.5 1.5v8q0 1.5-1.5 1.5H3q-1.5 0-1.5-1.5V8q0-1.5 1.5-1.5Z M22 10v4 M5 10v4 M8 10v4 M11 10v4 M14 10v4',
  speed:'M3.5 18a10 10 0 1 1 17 0H3.5Z M12 14l4-6',
  locate:'M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0 M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M1 12h3m16 0h3M12 1v3m0 16v3',
  route:'M8 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M8 18h10a3 3 0 0 0 0-6H6a3 3 0 0 1 0-6h10',
  wave:'M2 10v4 M6 6v12 M10 3v18 M14 7v10 M18 5v14 M22 10v4',
  down:'m6 9 6 6 6-6',up:'m6 15 6-6 6 6',
  text:'M4 7V4h16v3 M12 4v16 M8 20h8',
  eye:'M2 12Q12-3 22 12 12 27 2 12Z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  bolt:'M13.5 2 4 14h7l-.5 8L20 10h-7Z',
  send:'m21 3-7.5 18-3-7.5L3 10.5Z M10.5 13.5 21 3',
  game:'M8 6h8c4 0 5 5 6 11 .6 4-3.2 4.5-6 .3H8C5.2 21.5 1.4 21 2 17 3 11 4 6 8 6Z M6 12h4m-2-2v4 M15 13h.2 M18 10.5h.2',
  keyboard:'M3 5h18q1 0 1 1v12q0 1-1 1H3q-1 0-1-1V6q0-1 1-1Z M5 9h.2 M8.5 9h.2 M12 9h.2 M15.5 9h.2 M19 9h.2 M5 12h.2 M8.5 12h.2 M12 12h.2 M15.5 12h.2 M19 12h.2 M8 15h8',
  stand:'M2 7h4l2-2h10l3 3v3H6L2 9Z M6 11l3 4-3.5 5 M17 11l4 4-4 5 M10 11l3 4-2 4 M4 7V5',
  lie:'M2 12h4l2-2h10l3 3v3H6l-4-2Z M8 16l2 3H3 M17 16l4 3h-8 M4 12v-2',
  left:'M3 5v6h6 M3 11l6-5c6-4 12 0 12 6a8 8 0 0 1-8 8H9',
  right:'M21 5v6h-6 M21 11l-6-5C9 2 3 6 3 12a8 8 0 0 0 8 8h2',
  square:'M5.5 3H18q3 0 3 3v12q0 3-3 3H6q-3 0-3-3V6q0-3 2.5-3Z',
  pause:'M8.5 5v14 M15.5 5v14',play:'M6 4v16l14-8Z',
  nav:'M3 10 21 3l-7 18-3-8Z',plus:'M5 12h14 M12 5v14',minus:'M5 12h14',
  download:'M12 3v12 M7 10l5 5 5-5 M4 15v5h16v-5',
  trash:'M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6',close:'M5 5l14 14 M5 19 19 5',
  arrow:'M3 12h18m-6-6 6 6-6 6',
};
function icon(key) {
  const extra = key==='pause' ? 'stroke-width="4"' : key==='play' ? 'fill="currentColor"' : '';
  return '<svg class="ico" aria-hidden="true" viewBox="0 0 24 24"><path '+extra+' d="'+paths[key]+'"/></svg>';
}
all('[data-i]').forEach(el => el.outerHTML = icon(el.dataset.i));
