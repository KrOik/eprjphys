import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  AppStore,
  Router,
  VcsClient,
  formatRefFilenameSegment,
  mocks,
  normalizeBranchRef,
  resolveRefToCommit,
  state,
  vcsDiffKey,
  vcsRefreshAll,
  vcsSyncDiffState,
} from 'panel:review-bom-branches';

function createMockCtx() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    drawImage: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    closePath: vi.fn(),
    stroke: vi.fn(),
    fill: vi.fn(),
    arc: vi.fn(),
    clip: vi.fn(),
    rect: vi.fn(),
    setLineDash: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn(() => ({ width: 80 })),
    globalAlpha: 1,
    strokeStyle: '',
    fillStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
  };
}

function makeSampleVcsState() {
  return {
    branch: 'main',
    headCommit: {
      commit_id: '01efe04a99990001',
      message: 'Latest main commit',
      parent_ids: ['a4c91e0211110002'],
      timestamp_utc: '2026-02-03T09:30Z',
    },
    commits: [
      {
        commit_id: '01efe04a99990001',
        message: 'Latest main commit',
        parent_ids: ['a4c91e0211110002'],
        timestamp_utc: '2026-02-03T09:30Z',
      },
      {
        commit_id: '5858bb9c22220003',
        message: 'Power tree fix',
        parent_ids: ['a4c91e0211110002'],
        timestamp_utc: '2026-02-02T14:00Z',
      },
      {
        commit_id: 'a4c91e0211110002',
        message: 'Initial baseline',
        parent_ids: [],
        timestamp_utc: '2026-02-01T09:30Z',
      },
      {
        commit_id: '88b21f0933330004',
        message: 'Release v1.2.0',
        parent_ids: ['a4c91e0211110002'],
        timestamp_utc: '2026-02-02T10:00Z',
      },
      {
        commit_id: '88b21f0944440005',
        message: 'Ambiguous prefix sibling',
        parent_ids: ['a4c91e0211110002'],
        timestamp_utc: '2026-02-02T11:00Z',
      },
    ],
    branches: [
      { name: 'main', commit_id: '01efe04a99990001', is_current: true, is_protected: true },
      { name: 'feat/power-rev2', commit_id: '5858bb9c22220003', is_current: false, is_protected: false },
      { name: 'shared', commit_id: '01efe04a99990001', is_current: false, is_protected: false },
      { name: 'unborn-empty', commit_id: null, is_current: false, is_protected: false },
    ],
    tags: [
      { name: 'v1.2.0-rc1', commit_id: '88b21f0933330004' },
      { name: 'shared', commit_id: '88b21f0933330004' },
    ],
  };
}

describe('VcsClient pure ref helpers', () => {
  it('exports normalizeBranchRef, resolveRefToCommit, and formatRefFilenameSegment on VcsClient', () => {
    expect(VcsClient.normalizeBranchRef).toBe(normalizeBranchRef);
    expect(VcsClient.resolveRefToCommit).toBe(resolveRefToCommit);
    expect(VcsClient.formatRefFilenameSegment).toBe(formatRefFilenameSegment);
  });

  it('normalizes branch refs by stripping refs/heads/ prefix safely', () => {
    expect(normalizeBranchRef('refs/heads/main')).toBe('main');
    expect(normalizeBranchRef('refs/heads/feat/power-rev2')).toBe('feat/power-rev2');
    expect(normalizeBranchRef('main')).toBe('main');
    expect(normalizeBranchRef('refs/tags/v1.2.0')).toBe('refs/tags/v1.2.0');
    expect(normalizeBranchRef('  refs/heads/dev  ')).toBe('dev');
    expect(normalizeBranchRef('')).toBe('');
    expect(normalizeBranchRef(null)).toBe('');
    expect(normalizeBranchRef(undefined)).toBe('');
  });

  it('resolves prefixed branches, bare branches, prefixed/bare tags, HEAD, commit IDs, __WORKDIR__, and unknown refs', () => {
    const v = makeSampleVcsState();

    // Prefixed and bare branches
    expect(resolveRefToCommit('refs/heads/main', v)).toBe('01efe04a99990001');
    expect(resolveRefToCommit('refs/heads/feat/power-rev2', v)).toBe('5858bb9c22220003');
    expect(resolveRefToCommit('main', v)).toBe('01efe04a99990001');
    expect(resolveRefToCommit('feat/power-rev2', v)).toBe('5858bb9c22220003');
    expect(resolveRefToCommit('refs/heads/unborn-empty', v)).toBeNull();

    // Prefixed and bare tags
    expect(resolveRefToCommit('refs/tags/v1.2.0-rc1', v)).toBe('88b21f0933330004');
    expect(resolveRefToCommit('v1.2.0-rc1', v)).toBe('88b21f0933330004');

    // Disambiguation matching backend store.py (refs/heads vs refs/tags vs bare branch-before-tag)
    expect(resolveRefToCommit('refs/heads/shared', v)).toBe('01efe04a99990001');
    expect(resolveRefToCommit('refs/tags/shared', v)).toBe('88b21f0933330004');
    expect(resolveRefToCommit('shared', v)).toBe('01efe04a99990001');
    expect(resolveRefToCommit('refs/heads/v1.2.0-rc1', v)).toBeNull();
    expect(resolveRefToCommit('refs/tags/main', v)).toBeNull();

    // HEAD and ancestry
    expect(resolveRefToCommit('HEAD', v)).toBe('01efe04a99990001');
    expect(resolveRefToCommit('HEAD~1', v)).toBe('a4c91e0211110002');
    expect(resolveRefToCommit('HEAD~2', v)).toBeNull();
    expect(resolveRefToCommit('HEAD~bad', v)).toBeNull();
    expect(resolveRefToCommit('HEAD', { branches: [], tags: [], commits: [], headCommit: null })).toBeNull();

    // Raw commit IDs and prefixes
    expect(resolveRefToCommit('a4c91e0211110002', v)).toBe('a4c91e0211110002');
    expect(resolveRefToCommit('5858bb9c', v)).toBe('5858bb9c22220003');
    expect(resolveRefToCommit('88b21f09', v)).toBeNull(); // ambiguous prefix
    expect(resolveRefToCommit('deadbeef12345678', v)).toBe('deadbeef12345678'); // raw commit ID outside log window

    // __WORKDIR__, unknown, missing, and invalid refs
    expect(resolveRefToCommit('__WORKDIR__', v)).toBeNull();
    expect(resolveRefToCommit('refs/heads/deleted-branch', v)).toBeNull();
    expect(resolveRefToCommit('refs/tags/missing-tag', v)).toBeNull();
    expect(resolveRefToCommit('no-such-ref', v)).toBeNull();
    expect(resolveRefToCommit('', v)).toBeNull();
    expect(resolveRefToCommit(null, v)).toBeNull();
    expect(resolveRefToCommit(undefined, v)).toBeNull();
    expect(resolveRefToCommit('refs/heads/bad\\name', v)).toBeNull();
    expect(resolveRefToCommit('refs/heads/main', null)).toBeNull();
  });

  it('formats ref filename segments consistently by stripping refs/heads/ and refs/tags/', () => {
    expect(formatRefFilenameSegment('refs/heads/main')).toBe('main');
    expect(formatRefFilenameSegment('refs/heads/feat-power')).toBe('feat-power');
    expect(formatRefFilenameSegment('refs/heads/feat/power-rev2')).toBe('feat_power-rev2');
    expect(formatRefFilenameSegment('refs/tags/v1.2.0-rc1')).toBe('v1.2.0-rc1');
    expect(formatRefFilenameSegment('__WORKDIR__')).toBe('__WORKDIR__');
    expect(formatRefFilenameSegment('HEAD')).toBe('HEAD');
    expect(formatRefFilenameSegment('refs/heads/feature/very-long-branch-name-for-export')).toBe('feature_very-long-branch');
    expect(formatRefFilenameSegment('refs/heads/feature/short', 12)).toBe('feature_shor');
    expect(formatRefFilenameSegment(null)).toBe('');
    expect(formatRefFilenameSegment(undefined)).toBe('');
  });
});

describe('vcsDiffKey and vcsRefreshAll invalidation for prefixed branch refs', () => {
  afterEach(() => {
    VcsClient.resetDeps();
  });

  it('includes resolved branch tip commit IDs in vcsDiffKey and invalidates stale diffData on vcsRefreshAll', async () => {
    state.bridgeGeneration = 1;
    state.boardToken = 'tok-ref-1';
    state.boardDirty = false;
    state.workspaceError = '';
    state.workspaceErrorDetail = '';
    state.clearingVault = false;
    state.loadedBoardIdentity = { projectUuid: 'proj-1' };
    state.loadedDocumentUuid = 'doc-1';
    Object.assign(state.vcs, {
      repoRoot: '/repo/demo',
      boardPath: 'demo.epro2',
      projectKey: 'demo',
      initialized: true,
      branch: 'main',
      headCommit: { commit_id: '1111aaaa1111aaaa' },
      branches: [
        { name: 'main', commit_id: '1111aaaa1111aaaa', is_current: true },
        { name: 'feat', commit_id: '2222bbbb2222bbbb', is_current: false },
      ],
      tags: [],
      commits: [],
      diffBaseRef: 'refs/heads/main',
      diffHeadRef: 'refs/heads/feat',
      moveToleranceMm: 0.05,
      diffData: null,
      reviewData: null,
      diffError: null,
      diffErrorKey: null,
      reviewOwnsPair: true,
    });

    const bridgeRequest = vi.fn(async (path) => {
      if (path === '/api/v1/vcs/diff') {
        return {
          summary: { total_changes: 1 },
          base_geometry: {},
          head_geometry: {},
        };
      }
      if (path === '/api/v1/vcs/status') {
        return {
          initialized: true,
          branch: 'main',
          head_commit: { commit_id: '1111aaaa1111aaaa' },
          branches: [
            { name: 'main', commit_id: '1111aaaa1111aaaa', is_current: true },
            { name: 'feat', commit_id: '3333cccc3333cccc', is_current: false },
          ],
          tags: [],
          locks: [],
        };
      }
      if (path === '/api/v1/vcs/log') {
        return { commits: [{ commit_id: '1111aaaa1111aaaa', parent_ids: [] }] };
      }
      if (path === '/api/v1/vcs/ledger') {
        return { ledger: [] };
      }
      return {};
    });

    VcsClient.resolveDeps({
      state,
      bridgeRequest,
      showBanner: vi.fn(),
      showErrorBanner: vi.fn(),
      ensureFreshBoardSyncedForVcs: vi.fn().mockResolvedValue(true),
      vcsCurrentDiff: VcsClient.vcsCurrentDiff,
    });

    const initialKey = vcsDiffKey();
    expect(initialKey).toContain('1111aaaa1111aaaa');
    expect(initialKey).toContain('2222bbbb2222bbbb');

    // Run diff for refs/heads/main vs refs/heads/feat (also verifying payload preserves refs/heads/)
    const diff = await VcsClient.vcsRunDiff();
    expect(diff).toBeTruthy();
    expect(VcsClient.vcsCurrentDiff()).toBe(diff);
    expect(state.vcs.diffBaseRef).toBe('refs/heads/main');
    expect(state.vcs.diffHeadRef).toBe('refs/heads/feat');

    const diffCall = bridgeRequest.mock.calls.find(([p]) => p === '/api/v1/vcs/diff');
    expect(diffCall).toBeTruthy();
    expect(diffCall[2].base_ref).toBe('refs/heads/main');
    expect(diffCall[2].head_ref).toBe('refs/heads/feat');

    state.vcs.reviewData = { pins: [{ id: 'p1' }] };

    // Now branch 'feat' advances to 3333cccc3333cccc and vcsRefreshAll completes
    await vcsRefreshAll({ silent: true });

    const nextKey = vcsDiffKey();
    expect(nextKey).not.toBe(initialKey);
    expect(nextKey).toContain('3333cccc3333cccc');
    expect(VcsClient.vcsCurrentDiff()).toBeNull();
    expect(state.vcs.diffData).toBeNull();
    expect(state.vcs.reviewData).toBeNull();

    // Resetting base branch 'main' to an earlier commit also changes vcsDiffKey
    state.vcs.branches[0].commit_id = '0000dddd0000dddd';
    expect(vcsDiffKey()).not.toBe(nextKey);
    expect(vcsDiffKey()).toContain('0000dddd0000dddd');
    expect(vcsSyncDiffState()).toBe(false);
  });
});

describe('Versions A/B badges and ECN/BOM CSV export filenames', () => {
  let reviewPanel;
  let versionsPanel;
  let origVcsCurrentDiff;
  let origDownloadTextBlob;
  let downloadSpy;
  let testSeq = 0;

  beforeEach(() => {
    testSeq += 1;
    document.body.innerHTML =
      '<div id="edsWsPrimarySlot"></div>' +
      '<div id="edsWsSecondary"></div>' +
      '<div id="wsPanelReview" class="active"></div>' +
      '<div id="wsPanelVersions"></div>' +
      '<div id="edsInspectorTitle"></div>' +
      '<div id="edsInspectorBody"></div>';
    reviewPanel = document.getElementById('wsPanelReview');
    versionsPanel = document.getElementById('wsPanelVersions');

    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => (
      /** @type {any} */ ({ left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}) })
    ));

    vi.stubGlobal('showBanner', vi.fn());
    vi.stubGlobal('vcsRunDiff', vi.fn(async () => state.vcs.diffData));

    origVcsCurrentDiff = mocks.vcsCurrentDiff;
    origDownloadTextBlob = mocks.downloadTextBlob;
    downloadSpy = vi.fn();
    mocks.downloadTextBlob = downloadSpy;
    mocks.vcsCurrentDiff = () => state.vcs.diffData;

    const sample = makeSampleVcsState();
    state.connected = true;
    state.boardToken = 'tok-ui-' + testSeq;
    state.filename = 'demo_power.epro2';
    state.vcs.repoRoot = '/repo/demo-' + testSeq;
    state.vcs.boardPath = 'demo_power.epro2';
    state.vcs.initialized = true;
    state.vcs.branch = sample.branch;
    state.vcs.headCommit = sample.headCommit;
    state.vcs.commits = sample.commits;
    state.vcs.branches = sample.branches;
    state.vcs.tags = sample.tags;
    state.vcs.diffBaseRef = 'refs/heads/main';
    state.vcs.diffHeadRef = 'refs/heads/feat/power-rev2';
    state.vcs.diffBusy = false;
    state.vcs.diffData = {
      schema_version: '2.0',
      base_geometry: { outline: [[[0, 0], [10, 0], [10, 10], [0, 10]]] },
      head_geometry: { outline: [[[0, 0], [10, 0], [10, 10], [0, 10]]] },
      summary: { total_changes: 1, risk_counts: { critical: 0, high: 0, medium: 1, low: 0 } },
      bom_diff: {
        added: [{ refdes: 'C16', value: '4.7uF', footprint: '0603', lcsc_part: 'C19666', layer: 'F.Cu' }],
        removed: [],
        modified: [],
      },
      placement_diff: [],
      netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
      layer_diff: {},
      ecn_items: [
        { id: 'ECN-001', severity: 'medium', category: 'bom', refdes: 'C15', title: 'C15 updated' },
      ],
      physics_attribution: [],
    };
    AppStore.refresh();
  });

  afterEach(() => {
    mocks.vcsCurrentDiff = origVcsCurrentDiff;
    mocks.downloadTextBlob = origDownloadTextBlob;
  });

  function rowBadges(cid) {
    const row = versionsPanel.querySelector('.wsv-row[data-cid="' + cid + '"]');
    if (!row) return [];
    return [...row.querySelectorAll('.eds-role-badge')].map((el) => el.textContent?.trim());
  }

  it('renders A and B badges in Versions commit graph for refs/heads/, tags, HEAD, and commit IDs', () => {
    // 1. Prefixed branch refs
    state.vcs.diffBaseRef = 'refs/heads/main';
    state.vcs.diffHeadRef = 'refs/heads/feat/power-rev2';
    Router.navigate('versions');
    expect(rowBadges('01efe04a99990001')).toEqual(['基线 A']);
    expect(rowBadges('5858bb9c22220003')).toEqual(['目标 B']);
    expect(rowBadges('a4c91e0211110002')).toEqual([]);

    // 2. Prefixed tag and bare tag
    state.vcs.diffBaseRef = 'refs/tags/v1.2.0-rc1';
    state.vcs.diffHeadRef = 'v1.2.0-rc1';
    Router.refreshActive();
    expect(rowBadges('88b21f0933330004')).toEqual(['基线 A', '目标 B']);

    // 3. HEAD and raw commit ID
    state.vcs.diffBaseRef = 'a4c91e0211110002';
    state.vcs.diffHeadRef = 'HEAD';
    Router.refreshActive();
    expect(rowBadges('a4c91e0211110002')).toEqual(['基线 A']);
    expect(rowBadges('01efe04a99990001')).toEqual(['目标 B']);

    // 4. __WORKDIR__ and unknown ref render no A/B badges
    state.vcs.diffBaseRef = 'refs/heads/deleted-branch';
    state.vcs.diffHeadRef = '__WORKDIR__';
    Router.refreshActive();
    expect(versionsPanel.querySelectorAll('.eds-role-badge').length).toBe(0);
  });

  it('exports ECN CSV with clean branch/tag filenames matching BOM CSV sanitization rules', () => {
    state.vcs.diffBaseRef = 'refs/heads/main';
    state.vcs.diffHeadRef = 'refs/heads/feat-power';
    Router.navigate('review');
    const primaryBtn = document.querySelector('#edsWsPrimarySlot button');
    expect(primaryBtn).toBeTruthy();
    primaryBtn.click();

    expect(downloadSpy).toHaveBeenCalledTimes(1);
    expect(downloadSpy.mock.calls[0][1]).toBe('eprjphys_ecn_main_vs_feat-power.csv');

    // Also verify slash-containing branch and refs/tags/ prefix match BOM CSV sanitization
    state.vcs.diffBaseRef = 'refs/tags/v1.2.0-rc1';
    state.vcs.diffHeadRef = 'refs/heads/feat/power-rev2';
    primaryBtn.click();
    expect(downloadSpy).toHaveBeenCalledTimes(2);
    expect(downloadSpy.mock.calls[1][1]).toBe('eprjphys_ecn_v1.2.0-rc1_vs_feat_power-rev2.csv');

    // Compare with BOM CSV filename on the same pair
    reviewPanel.querySelector('[data-rev-tab="bom"]').click();
    reviewPanel.querySelector('#wsRevExportBomCsv').click();
    expect(downloadSpy).toHaveBeenCalledTimes(3);
    expect(downloadSpy.mock.calls[2][1]).toBe('eprjphys_bom_v1.2.0-rc1_vs_feat_power-rev2.csv');
  });
});
