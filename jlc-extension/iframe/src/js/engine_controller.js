  // Loaded only inside the workbench, never on EDA activation.
  const EngineController = (() => {
    const drawer = $('engineDrawer');
    const labels = {
      PROBING: '正在检测计算环境',
      PERMISSION_REQUIRED: '请开启外部交互权限',
      UNAVAILABLE: '本地后端未连接',
      NOT_INSTALLED: '尚未安装',
      DOWNLOADING: '正在获取引擎',
      INSTALLING: '请完成部署',
      STARTING: '正在启动',
      READY: '本地引擎就绪',
      BUSY: '正在计算',
      DRAINING: '正在等待任务完成',
      RECOVERING: '正在恢复连接',
      INCOMPATIBLE: '需要匹配版本',
      FAILED: '引擎连接失败',
    };
    let phase = 'PROBING',
      current = null,
      probe = null,
      timer = 0,
      retry = 0,
      wakeTried = false;
    let lastAddress = '';
    let lastInstance = '',
      dismissed = false,
      closed = false,
      bundle = null;
    const later = [400, 900, 1800, 3500, 7000];
    function text(id, value) {
      $(id).textContent = value;
    }
    function observeTask() {
      if (current && !probe) schedule(300);
    }
    function open() {
      if (current && !probe) schedule(150);
      if (!drawer.open) drawer.showModal();
      if (current)
        bridgeRequest('/status', 'GET', null, { timeoutMs: 2000 })
          .then((d) => {
            text(
              'engineTechnical',
              getValidatedBridgeBase() +
                ' · PID ' +
                d.pid +
                ' · ' +
                d.instance_id +
                ' · ' +
                d.ownership +
                ' · 日志位于 %LOCALAPPDATA%\\eprjphys\\logs',
            );
          })
          .catch(() => {});
    }
    function render(next, msg = '') {
      phase = next;
      const d = current || {},
        j = d.jobs || {},
        c = d.clients || {};
      const ready = phase === 'READY' || phase === 'BUSY';
      const update = d.update_state === 'UPDATE_READY';
      const title =
        labels[phase] +
        (ready ? ' · v' + d.version + ' · ' + j.running + ' 运行 / ' + j.queued + ' 等待' : '') +
        (update ? ' · 可更新' : d.update_state === 'DOWNLOADING' ? ' · 正在下载' : '');
      if (state.connected !== ready) setConnStatus(ready, title, d);
      text('connPill', title);
      text('enginePhase', labels[phase]);
      text(
        'engineMessage',
        msg ||
          (ready
            ? '计算在本机完成。关闭面板不会打断其他客户端。'
            : '需要计算的操作暂不可用，已有结果可能过期。'),
      );
      text(
        'engineStats',
        current
          ? 'v' +
              d.version +
              ' · ' +
              d.uptime_s +
              ' 秒 · 面板 ' +
              (c.eda || 0) +
              ' · MCP ' +
              (c.mcp || 0) +
              ' · CLI ' +
              (c.cli || 0) +
              ' · ' +
              (d.ownership === 'manual' ? '手动启动' : '按需托管')
          : '',
      );
      $('engineWake').hidden = !hasEda() || !eda.sys_Window?.open || ready || phase === 'DRAINING';
      $('engineApply').hidden = !update || phase === 'DRAINING';
      const jobs = $('engineJobs');
      jobs.replaceChildren();
      for (const item of (j.items || []).concat((j.recent || []).slice(0, 4))) {
        const row = document.createElement('div');
        row.className = 'engineJob';
        const status = {
          RUNNING: '执行中',
          SUCCEEDED: '完成',
          FAILED: '失败',
          CANCELLED: '已取消',
          TIMED_OUT: '超时',
        };
        row.textContent =
          item.label +
          ' · ' +
          (item.position ? '排队 ' + item.position : status[item.state] || item.state) +
          ' · ' +
          item.elapsed_s +
          ' 秒';
        if (item.mine && item.lane !== 'write') {
          const button = document.createElement('button');
          button.className = 'btn';
          button.textContent = '取消我的任务';
          button.onclick = () =>
            bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: item.id }).then(refresh).catch(failure);
          row.append(button);
        }
        jobs.append(row);
      }
      if (!jobs.childElementCount) jobs.textContent = '暂无运行中的任务';
    }
    function failure(err) {
      const info = typeof normalizeError === 'function' ? normalizeError(err, '引擎操作失败') : null;
      text('engineHint', (info && info.message) || truncateErrorText(err, 180));
    }
    let hasBootstrapper = false;
    async function readPackage() {
      if (bundle) return bundle;
      const file = hasEda() && await eda.sys_FileSystem?.getExtensionFile?.('engine/package.json');
      if (!file) return null;
      bundle = JSON.parse(await file.text());
      text(
        'enginePackage',
        'Windows x64 · ' +
          bundle.version +
          ' · ' +
          (bundle.offline ? '已内置' : '授权后下载') +
          ' ' +
          Math.ceil(bundle.size / 1048576) +
          ' MB · 当前用户目录',
      );
      return bundle;
    }
    async function verifyRelease(info) {
      const fs = eda.sys_FileSystem;
      const [manifest, publicKey] = await Promise.all([
        fs.getExtensionFile('engine/release.json'), fs.getExtensionFile('engine/key.xml')
      ]);
      if (!manifest || !publicKey || !window.crypto?.subtle) throw Error('缺少引擎签名或验证环境。');
      const signed = JSON.parse(await manifest.text());
      const doc = new DOMParser().parseFromString(await publicKey.text(), 'application/xml');
      const field = name => doc.querySelector(name).textContent.trim()
        .replaceAll('+','-').replaceAll('/','_').replace(/=+$/, '');
      const alg = { name:'RSASSA-PKCS1-v1_5', hash:'SHA-256' };
      const key = await crypto.subtle.importKey('jwk',
        { kty:'RSA', n:field('Modulus'), e:field('Exponent') },alg,false,['verify']);
      const bytes = str => Uint8Array.from(atob(str), c=>c.charCodeAt(0));
      const payload = bytes(signed.payload);
      if (!(await crypto.subtle.verify(alg, key, bytes(signed.signature), payload)))
        throw Error('发布清单签名无效，已停止部署。');
      const m = JSON.parse(new TextDecoder().decode(payload));
      if (m.platform!=='win-x64' || m.protocol!==1 || m.version!==info.version || m.size!==info.size)
        throw Error('部署清单与当前插件不兼容。');
    }
    async function install(offline) {
      if (!hasBootstrapper || $('engineInstall').disabled) return;
      $('engineInstall').disabled = $('engineOffline').disabled = true;
      text('engineHint', '正在核验发布清单与引导程序…');
      try { await exportBootstrap(offline); }
      finally { $('engineInstall').disabled = $('engineOffline').disabled = false; }
    }
    async function exportBootstrap(offline) {
      const info = await readPackage();
      await verifyRelease(info);
      if (
        !info.offline &&
        (info.dev || (eda.sys_Environment?.isOfflineMode && (await eda.sys_Environment.isOfflineMode())))
      )
        offline = true;
      const file = await eda.sys_FileSystem.getExtensionFile('engine/Bootstrap.exe');
      if (!file || !window.crypto?.subtle) throw Error('无法验证引导程序，请检查插件完整性。');
      const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
      const hash = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
      if (hash !== info.bootstrap_sha256) throw Error('引导程序校验失败，已停止部署。');
      const name = offline ? 'EprjPhys-Offline.exe' : 'EprjPhys-Bootstrap.exe';
      await eda.sys_FileSystem.saveFile(file, name);
      text(
        'engineHint',
        '请运行保存的 ' +
          name +
          (offline && !info.offline ? '，并选择签名离线包。' : '，按提示确认。') +
          '完成后返回此面板即可连接。',
      );
      if (!current) {
        dismissed = false;
        render('INSTALLING');
        retry = 0;
        schedule(1500);
      }
    }
    function launch(action) {
      if (!hasEda() || !eda.sys_Window?.open) throw Error(hasBootstrapper ? '请运行已保存的引导程序。' : '请手动启动本地后端。');
      if (action === 'deploy' && current?.update_state === 'OFFLINE') {
        text('engineHint', '当前是离线模式。请使用新版离线插件或签名离线包更新。');
        return;
      }
      eda.sys_Window.open('eprjphys://' + action, '_blank');
      text('engineHint', hasBootstrapper ? '若系统未响应，请运行已保存的引导程序或重新导出。' : '若系统未响应，请手动启动本地后端。');
      if (!current) render('STARTING');
      retry = 0;
      schedule(500);
    }
    function schedule(ms) {
      clearTimeout(timer);
      if (!closed) timer = setTimeout(refresh, ms);
    }
    async function refresh() {
      if (probe || closed) return probe;
      clearTimeout(timer);
      probe = (async () => {
        const addr = getValidatedBridgeBase();
        if (lastAddress && lastAddress !== addr) current = null;
        lastAddress = addr;
        const first = !current;
        const d = first ? await bridgeRequest('/health', 'GET', null, { timeoutMs: 2000 }) : current;
        if (!d.ok || d.service !== 'eprjphys') throw Error('端口已被其他服务占用，未连接。');
        if (d.protocol_version !== 1 || !d.instance_id) {
          current = null;
          render('INCOMPATIBLE', '当前引擎与插件协议不匹配，请结束旧版引擎后修复。');
          if (!dismissed) open();
          return;
        }
        const snap = await bridgeRequest(
          '/api/v1/lifecycle/' + (first ? 'register' : 'heartbeat'),
          'POST',
          { kind: 'eda' },
          { timeoutMs: 3000 },
        );
        if (snap.instance_id !== d.instance_id) {
          current = null;
          schedule(100);
          return;
        }
        const switched = lastInstance && lastInstance !== snap.instance_id;
        if (switched) {
          // Keep the last token for offline recovery. A fresh engine will
          // report BOARD_TOKEN_NOT_FOUND and analysis can replay the sealed upload.
          if (!state.lastUpload?.sealed) state.boardToken = null;
          state.analysisCache.clear();
          state.analysis = null;
          state.lastHealthOtaRevision = '';
        }
        current = Object.assign({}, d, snap);
        lastInstance = snap.instance_id;
        retry = 0;
        try {
          localStorage.setItem('eprjphys.wasManaged', String(current.ownership === 'managed'));
        } catch (_) {}
        const drained = phase === 'DRAINING';
        if (snap.lifecycle_state === 'DRAINING') render('DRAINING', '暂停新任务，等待计算与其他客户端释放。');
        else {
          render(snap.jobs.running ? 'BUSY' : 'READY');
          if (first || drained) {
            $('engineSetup').open = false;
            if (drawer.open && !dismissed) drawer.close();
            text('engineHint', '');
            onEngineReady(current);
          }
        }
        schedule(drawer.open || snap.jobs.running || phase === 'DRAINING' ? 2000 : 15000);
      })()
        .catch((err) => {
          const wasOnline = !!current;
          current = null;
          const info = typeof normalizeError === 'function' ? normalizeError(err, '引擎连接异常') : null;
          const rawReason = typeof truncateErrorText === 'function'
            ? truncateErrorText((err && err.message) || err, 400)
            : String((err && err.message) || err).slice(0, 400);
          const permission = (info && info.code === 'PERMISSION_DENIED') || /permission|权限|forbidden/i.test(rawReason);
          if (permission || /端口已被/.test(rawReason)) {
            render(
              permission ? 'PERMISSION_REQUIRED' : 'FAILED',
              (info && info.message) || rawReason,
            );
          } else {
            let managed = false;
            try {
              managed = localStorage.getItem('eprjphys.wasManaged') === 'true';
            } catch (_) {}
            if (
              managed &&
              lastAddress === DEFAULT_BRIDGE_URL &&
              !wakeTried &&
              hasEda() &&
              phase !== 'DRAINING'
            ) {
              wakeTried = true;
              try {
                launch('start');
                return;
              } catch (_) {}
            }
            render(
              wasOnline ? 'RECOVERING' : 'UNAVAILABLE',
              wasOnline
                ? '连接中断，正在尝试恢复。请勿重复提交写操作。'
                : '本地后端未连接，需先启动后端。',
            );
            text('engineTechnical', (info && info.detail) || rawReason);
            if (retry < later.length) schedule(later[retry++]);
          }
          $('engineSetup').open = true;
          if (!dismissed && !drawer.open && hasEda() && (retry >= 2 || permission)) open();
        })
        .finally(() => {
          probe = null;
        });
      return probe;
    }
    function retryNow() {
      retry = 0;
      return refresh();
    }
    function init() {
      const pill = $('connPill');
      pill.tabIndex = 0;
      pill.setAttribute('role', 'button');
      pill.onclick = open;
      pill.onkeydown = (e) => {
        if (e.key === 'Enter' || e.key === ' ') open();
      };
      drawer.onclose = () => {
        dismissed = true;
      };
      for (const [id, fn] of Object.entries({
        CopyCommand: async () => {
          const ok = await copyTextToClipboard(SERVE_START_CMD);
          text('engineHint', ok ? '已复制启动命令' : SERVE_START_CMD);
        },
        Close: () => drawer.close(),
        Later: () => drawer.close(),
        Wake: () => launch('start'),
        Retry: retryNow,
        Install: () => install(false),
        Offline: () => install(true),
        Repair: () => launch('repair'),
        Check: () => launch('deploy'),
        Apply: () => launch('deploy'),
      }))
        $('engine' + id).onclick = () => Promise.resolve().then(fn).catch(failure);
      $('engineRepair').hidden = !hasEda() || !eda.sys_Window?.open;
      readPackage().then((info) => {
        hasBootstrapper = Boolean(info);
        if (info?.dev && !info.offline) {
          text('enginePackage', 'Windows x64 · ' + info.version + ' · 测试版，请选择配套的 .epengine 离线包。');
        }
      }).catch(failure).finally(() => {
        for (const id of ['engineInstallGuide', 'engineInstall', 'engineOffline', 'engineUpdates']) {
          $(id).hidden = !hasBootstrapper;
        }
        $('engineCopyCommand').hidden = hasBootstrapper;
        if (!hasBootstrapper) {
          text('enginePackage', '当前扩展未包含引导程序，需手动启动本地后端服务（或安装完整构建版扩展）。');
        }
      });
      window.addEventListener('pagehide', () => {
        closed = true;
        clearTimeout(timer);
        if (current) bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }).catch(() => {});
      });
      render('PROBING');
      refresh();
    }
    return {
      init,
      retryNow,
      open,
      observeTask,
      get phase() {
        return phase;
      },
    };
  })();
