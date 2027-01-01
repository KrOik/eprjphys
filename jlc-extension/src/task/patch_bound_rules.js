  async function syncDiffRules(diffPairs, equalGroups) {
    return runWrite(() => syncBoundRules(diffPairs, equalGroups));
  }

  async function syncBoundRules(diffPairs, equalGroups) {
    await assertWriteAllowed();
    const out = {
      ok: true,
      diffPairsCreated: [],
      diffPairsExisting: [],
      equalGroupsCreated: [],
      equalGroupsExisting: [],
      equalGroupNetsAdded: [],
      errors: [],
    };
    if (typeof eda === 'undefined' || !eda || !eda.pcb_Drc) {
      out.ok = false;
      out.errors.push('EDA_DRC_API_UNAVAILABLE');
      return out;
    }

    const pairsList = Array.isArray(diffPairs) ? diffPairs : [];
    if (pairsList.length > 0) {
      const existingNames = new Set();
      const existingNetKeys = new Set();
      try {
        if (typeof eda.pcb_Drc.getAllDifferentialPairs === 'function') {
          const existing = await eda.pcb_Drc.getAllDifferentialPairs();
          assertCanExecute();
          if (Array.isArray(existing)) {
            for (let i = 0; i < existing.length; i += 1) {
              const item = existing[i];
              if (typeof item === 'string' && item) {
                existingNames.add(item);
              } else if (item && typeof item === 'object') {
                const nm = firstDefined(item.name, item.pairName, item.id);
                if (nm) existingNames.add(String(nm));
                const pn = firstDefined(item.positiveNet, item.positive_net, item.positive, item.posNet, item.p);
                const nn = firstDefined(item.negativeNet, item.negative_net, item.negative, item.negNet, item.n);
                if (pn && nn) {
                  existingNetKeys.add([String(pn), String(nn)].sort().join('\0'));
                }
              }
            }
          }
        }
      } catch (err) {
        if (isGuardFailureError(err)) throw err;
        out.errors.push('getAllDifferentialPairs: ' + (err && err.message ? err.message : String(err)));
      }

      for (let i = 0; i < pairsList.length; i += 1) {
        const pair = pairsList[i];
        if (!pair || typeof pair !== 'object') continue;
        const pos = String(firstDefined(pair.positive_net, pair.positiveNet, pair.positive, pair.pos_net, pair.p)).trim();
        const neg = String(firstDefined(pair.negative_net, pair.negativeNet, pair.negative, pair.neg_net, pair.n)).trim();
        const name = String(firstDefined(pair.name, pair.pair, pos && neg ? pos + '_' + neg : '')).trim();
        if (!name || !pos || !neg) continue;
        const netKey = [pos, neg].sort().join('\0');
        if (existingNames.has(name) || existingNetKeys.has(netKey)) {
          out.diffPairsExisting.push(name);
          continue;
        }
        if (typeof eda.pcb_Drc.createDifferentialPair !== 'function') {
          out.errors.push('createDifferentialPair unavailable');
          continue;
        }
        await assertWriteAllowed();
        try {
          if (await eda.pcb_Drc.createDifferentialPair(name, pos, neg) === false) throw new Error('RULE_WRITE_REJECTED');
          assertCanExecute();
          existingNames.add(name);
          existingNetKeys.add(netKey);
          out.diffPairsCreated.push(name);
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          out.errors.push('createDifferentialPair(' + name + '): ' + (err && err.message ? err.message : String(err)));
        }
      }
    }

    const groupsList = Array.isArray(equalGroups) ? equalGroups : [];
    if (groupsList.length > 0) {
      const existingGroups = new Map();
      try {
        if (typeof eda.pcb_Drc.getAllEqualLengthNetGroups === 'function') {
          const existing = await eda.pcb_Drc.getAllEqualLengthNetGroups();
          assertCanExecute();
          if (Array.isArray(existing)) {
            for (let i = 0; i < existing.length; i += 1) {
              const item = existing[i];
              if (typeof item === 'string' && item) {
                existingGroups.set(item, new Set());
              } else if (item && typeof item === 'object') {
                const nm = firstDefined(item.name, item.groupName, item.id);
                if (nm) {
                  const nets = Array.isArray(item.nets)
                    ? item.nets
                    : Array.isArray(item.netNames)
                      ? item.netNames
                      : [];
                  existingGroups.set(String(nm), new Set(nets.map((n) => String(n))));
                }
              }
            }
          }
        }
      } catch (err) {
        if (isGuardFailureError(err)) throw err;
        out.errors.push('getAllEqualLengthNetGroups: ' + (err && err.message ? err.message : String(err)));
      }

      for (let i = 0; i < groupsList.length; i += 1) {
        const grp = groupsList[i];
        if (!grp || typeof grp !== 'object') continue;
        const name = String(firstDefined(grp.name, grp.groupName)).trim();
        const nets = Array.isArray(grp.nets)
          ? grp.nets.map((n) => String(n).trim()).filter(Boolean)
          : [];
        if (!name) continue;
        let memberSet = existingGroups.get(name);
        if (memberSet) {
          out.equalGroupsExisting.push(name);
        } else {
          if (typeof eda.pcb_Drc.createEqualLengthNetGroup !== 'function') {
            out.errors.push('createEqualLengthNetGroup unavailable');
            continue;
          }
          await assertWriteAllowed();
          try {
            if (await eda.pcb_Drc.createEqualLengthNetGroup(name) === false) throw new Error('RULE_WRITE_REJECTED');
            assertCanExecute();
            memberSet = new Set();
            existingGroups.set(name, memberSet);
            out.equalGroupsCreated.push(name);
          } catch (err) {
            if (isGuardFailureError(err)) throw err;
            out.errors.push('createEqualLengthNetGroup(' + name + '): ' + (err && err.message ? err.message : String(err)));
            continue;
          }
        }
        if (typeof eda.pcb_Drc.addNetToEqualLengthNetGroup === 'function') {
          for (let j = 0; j < nets.length; j += 1) {
            const netName = nets[j];
            if (memberSet.has(netName)) continue;
            await assertWriteAllowed();
            try {
              if (await eda.pcb_Drc.addNetToEqualLengthNetGroup(name, netName) === false) throw new Error('RULE_WRITE_REJECTED');
              assertCanExecute();
              memberSet.add(netName);
              out.equalGroupNetsAdded.push({ group: name, net: netName });
            } catch (err) {
              if (isGuardFailureError(err)) throw err;
              out.errors.push(
                'addNetToEqualLengthNetGroup(' + name + ',' + netName + '): ' +
                  (err && err.message ? err.message : String(err)),
              );
            }
          }
        }
      }
    }

    if (out.errors.length > 0) out.ok = false;
    return out;
  }

