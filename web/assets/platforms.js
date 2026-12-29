// Only public page domains handled by our bundled extractors and allowed by the site.
// These local marks avoid sending visitors' addresses to third-party icon servers.
const platforms = (() => {
  const note = 'M14 5h5c0 4 2.5 6 6 6v5c-2 0-4-.6-6-2v7a7.7 7.7 0 1 1-8-7.8v5a2.8 2.8 0 1 0 3 2.8z';
  const music = '<path transform="translate(-1,-1)" fill="#24f6ef" d="' + note + '"/>' +
    '<path transform="translate(1,1)" fill="#fe245c" d="' + note + '"/><path d="' + note + '"/>';
  const list = [
    ['douyin', '抖音', 'douyin.com iesdouyin.com', '#15151e', music],
    ['wechat_channels', '微信视频号', 'weixin.qq.com', '#ff9329',
      '<path d="M16 17C12 9 10 7 7 11c-6 9 2 18 8 7l2-4c5-10 13-3 9 6-3 6-7 4-10-3Z" fill="none" stroke="white" stroke-width="3.2"/>'],
    ['kuaishou', '快手', 'kuaishou.com kuaishou.cn kwai.com gifshow.com', '#ff5122',
      '<g fill="none" stroke="white" stroke-width="2.6"><circle cx="10.5" cy="8" r="4"/><circle cx="21.5" cy="8" r="4"/><rect x="6" y="14" width="14" height="13" rx="4"/><path d="m20 18 6-3v11l-6-3z"/></g>'],
    ['bilibili', '哔哩哔哩', 'bilibili.com b23.tv', '#fb739c',
      '<g fill="none" stroke="white" stroke-width="2.6" stroke-linecap="round"><rect x="5" y="10" width="22" height="16" rx="5"/><path d="m10 5 4 5m8-5-4 5m-7 6v3m10-3v3"/></g>'],
    ['youtube', 'YouTube', 'youtube.com youtu.be', '',
      '<rect x="1" y="6" width="30" height="20" rx="6" fill="#ff172f"/><path d="M13 11v10l9-5z"/>'],
    ['tiktok', 'TikTok', 'tiktok.com', '#07070a', music],
    ['twitter', 'X / Twitter', 'x.com twitter.com', '#101115',
      '<path d="M5 5h6.7L27 27h-6.7ZM25.5 5 6.5 27" stroke="white" stroke-width="1.8" fill="none"/>'],
    ['instagram', 'Instagram', 'instagram.com', '',
      '<rect width="32" height="32" rx="9" class="instagram-bg"/><g fill="none" stroke="white" stroke-width="2.4"><rect x="5.5" y="5.5" width="21" height="21" rx="6"/><circle cx="16" cy="16" r="5"/></g><circle cx="22.5" cy="9.5" r="1.5"/>'],
    ['twitch', 'Twitch', 'twitch.tv', '#8746ef',
      '<path d="M7 5h20v14l-6 6h-5l-4 4v-4H5V9zm3 2v14h5v3l3-3h4l3-3V7z" fill-rule="evenodd"/><path d="M14 10h2v7h-2zm6 0h2v7h-2z"/>'],
    ['douyu', '斗鱼', 'douyu.com', '#ff7417',
      '<path d="M4 9l6 3q9-11 19 4Q19 30 10 20l-6 3z"/><circle cx="21" cy="15" r="2" fill="#ef7319"/>'],
    ['huya', '虎牙', 'huya.com', '#ffab11',
      '<path d="M4 6l6 3h12l6-3-2 8q0 12-10 13Q6 26 6 14Z"/><path stroke="#272018" stroke-width="2.5" d="m8 15 5 2m6 0 5-2m-10 6h4"/>'],
    ['kick', 'Kick', 'kick.com', '#14171b','<path fill="#54fa19" d="M6 5h7v8h3V9h4V5h7v8h-4v6h4v8h-7v-4h-4v-4h-3v8H6z"/>'],
    ['facebook', 'Facebook', 'facebook.com', '#1979f1', '<path d="M14 32V19h-4v-5h4v-3c0-6 4-8 10-7v5q-5-1-5 3v2h5l-1 5h-4v13z"/>'],
    ['dailymotion', 'Dailymotion', 'dailymotion.com', '#1424ff',
      '<path d="M24 4v21h-5v-1a8 8 0 1 1 0-14V5zM19 17a4 4 0 1 0-8 0 4 4 0 0 0 8 0" fill-rule="evenodd"/>'],
    ['twitcasting', 'TwitCasting', 'twitcasting.tv', '#2185cb','<path d="M6 10h13v13H6zm14 4 6-4v13l-6-4z"/>'],
    ['chzzk', 'CHZZK', 'chzzk.naver.com', '#0f1418','<path fill="#00ffa3" d="M5 5h22l-9 14h9l-6 8H5l9-14H5z"/>'],
    ['soop', 'SOOP', 'sooplive.co.kr', '#0759f2', '<path d="M23 8c-14-5-21 6-7 8s7 13-7 8" fill="none" stroke="white" stroke-width="5"/>'],
    ['bigo', 'BIGO LIVE', 'bigo.tv', '#02c9bb','<path d="M7 13q0-9 9-6 9-3 9 6v9Q16 30 7 22z"/><circle cx="12" cy="16" r="2" fill="#185861"/><circle cx="20" cy="16" r="2" fill="#185861"/>'],
  ].map(([id, label, hosts, color, art]) => ({id, label, hosts: hosts.split(' '),
    mark: '<svg class="platform-icon ' + id + '" aria-hidden="true" viewBox="0 0 32 32" fill="white">' +
      (color ? '<rect width="32" height="32" rx="8" fill="' + color + '"/>' : '') + art + '</svg>'}));

  function find(url, name = '') {
    let host;
    try { host = new URL(url).hostname; } catch {}
    const key = String(name).toLowerCase();
    return list.find(p => p.hosts.some(h => host === h || host?.endsWith('.' + h))) ||
      list.find(p => key.includes(p.id) || name === p.label || (key === 'x' && p.id === 'twitter'));
  }
  return {find, works: list.filter(p => p.id !== 'bigo'),
    live: list.filter(p => !['wechat_channels', 'twitter', 'instagram'].includes(p.id))};
})();
