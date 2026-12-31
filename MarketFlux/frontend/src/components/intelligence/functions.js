import { BarChart3, Newspaper, Filter, Globe } from 'lucide-react';

/* Single source of truth for the Research hub functions. */
export const FUNCTIONS = [
  { code: 'RES', tab: 'research', n: 1, label: 'Signals', desc: 'Morning briefing, quant scores & memos', icon: BarChart3, aliases: ['res', 'research', 'idea', 'ideas', 'sig', 'signals'] },
  { code: 'N', tab: 'news', n: 2, label: 'News', desc: 'Live sentiment-tagged headlines', icon: Newspaper, aliases: ['n', 'news', 'headlines'] },
  { code: 'SCR', tab: 'screener', n: 3, label: 'Screener', desc: 'Equity screen & filters', icon: Filter, aliases: ['scr', 'screen', 'screener'] },
  { code: 'MAC', tab: 'macro', n: 4, label: 'Macro', desc: 'Regime, rates & cross-asset', icon: Globe, aliases: ['mac', 'macro', 'regime'] },
];

export const TAB_VALUES = FUNCTIONS.map((f) => f.tab);

export function findFunction(token) {
  const q = String(token).toLowerCase();
  return FUNCTIONS.find((f) => f.code.toLowerCase() === q || f.aliases.includes(q));
}

export function functionByTab(tab) {
  return FUNCTIONS.find((f) => f.tab === tab);
}
