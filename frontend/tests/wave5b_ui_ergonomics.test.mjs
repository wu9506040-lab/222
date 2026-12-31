import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => fs.readFileSync(path.join(root, rel), 'utf8');

test('Wave 5B U16-U28: ui-interaction-v5b.css is imported and defines responsive touch targets', () => {
  const mainTsx = read('src/main.tsx');
  assert.match(mainTsx, /ui-interaction-v5b\.css/, 'main.tsx must import ui-interaction-v5b.css');

  const css = read('src/styles/ui-interaction-v5b.css');
  assert.match(css, /\.ui-toolbar-group/, 'U16 toolbar group styling required');
  assert.match(css, /\.ui-table-pager/, 'U19 table pager bar styling required');
  assert.match(css, /\.ui-bulk-bar/, 'U20 bulk action bar styling required');
  assert.match(css, /\.ui-quickstart-rail/, 'U25 quickstart rail styling required');
  assert.match(css, /\.ui-clickable-row/, 'U26 clickable row styling required');
  assert.match(css, /\.ui-undo-badge/, 'U27 undo stack badge styling required');
  assert.match(css, /@media\s*\(max-width:\s*1024px\)/, 'U28 tablet breakpoint required');
  assert.match(css, /@media\s*\(max-width:\s*640px\)/, 'U28 mobile 390px breakpoint required');
  assert.match(css, /min-height:\s*44px/, 'U28 mobile touch target >= 44px required');
});

test('Wave 5B U17: CommandPalette indexes config sections & M1-M25 modeling hub and MfgModelingHubPanel has instant search', () => {
  const cmd = read('src/components/common/CommandPalette.tsx');
  assert.match(cmd, /CONFIG_AND_MODELING_ITEMS/, 'CommandPalette must include config & modeling items');
  assert.match(cmd, /\/config\?tab=modeling&sub=m18/, 'CommandPalette must link to M18 modeling tab');
  assert.match(cmd, /\/config\?tab=modeling&sub=m25/, 'CommandPalette must link to M25 modeling tab');

  const hub = read('src/components/config/MfgModelingHubPanel.tsx');
  assert.match(hub, /mfg-hub-search/, 'MfgModelingHubPanel must provide quick search input');
  assert.match(hub, /useSearchParams/, 'MfgModelingHubPanel must sync ?sub= URL parameter');
});

test('Wave 5B U18/U23/U25/U27: App mounts QuickStartRail and ShortcutHelpModal', () => {
  const app = read('src/App.tsx');
  assert.match(app, /QuickStartRail/, 'App must mount QuickStartRail');
  assert.match(app, /ShortcutHelpModal/, 'App must mount ShortcutHelpModal');

  const qs = read('src/components/common/QuickStartAndShortcuts.tsx');
  assert.match(qs, /3 步计划主路径/, 'U18/U25 3-step quickstart rail required');
  assert.match(qs, /shortcut-help-modal/, 'U23 shortcut help modal required');
  assert.match(qs, /undo-stack-badge/, 'U27 undo stack badge required');
});

test('Wave 5B U19-U21/U27: DecisionCenterPage wires URL filter sync, pagination, sorting, bulk CSV & UndoStackBadge', () => {
  const dec = read('src/pages/DecisionCenterPage.tsx');
  assert.match(dec, /urlParam:\s*'q'/, 'U21 DecisionCenterPage must sync search to URL ?q=');
  assert.match(dec, /DecisionTasksTable/, 'U19-U20 DecisionCenterPage must render DecisionTasksTable');
  const tbl = read('src/components/DecisionTasksTable.tsx');
  assert.match(tbl, /useTablePagerSort/, 'U19 DecisionTasksTable must wire pagination & sorting');
  assert.match(tbl, /TablePagerBar/, 'U19 DecisionTasksTable must render TablePagerBar');
  assert.match(tbl, /bulk-action-bar/, 'U20 DecisionTasksTable must render bulk action bar');
  assert.match(dec, /UndoStackBadge/, 'U27 DecisionCenterPage must render UndoStackBadge');

  const hook = read('src/hooks/usePersistedFilter.ts');
  assert.match(hook, /URLSearchParams/, 'U21 usePersistedFilter must support bidirectional URLSearchParams');
});

test('Wave 5B U22: SearchableSelect provides accessible combobox filtering', () => {
  const sel = read('src/components/common/SearchableSelect.tsx');
  assert.match(sel, /role="combobox"/, 'U22 SearchableSelect must use accessible combobox role');
  assert.match(sel, /role="listbox"/, 'U22 SearchableSelect must use accessible listbox role');
});
