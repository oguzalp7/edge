# 🛡️ Edge Plugin Core Rules & Tooling Protocol

Evrensel araç hiyerarşisi, izolasyon ve standart protokolü (tüm çalışma alanları).

---

## 🧭 0. Cross-OS Runtime Doctrine
- `windows`, `wsl`, `macos` ve `linux` eşit desteklenir (`~/.edge/machine.json`, `tools/common/env.py`, `tools/common/paths.py`); tek OS/kullanıcı varsayımı yapılmaz.
- Yalnızca Windows host bir WSL2 reposunu hedeflerken `wsl --cd <linux_path> ...` kullanılır; yerel projelerde yerel kabuk/runtime çalışır.

---

## 🌳 0.1 Zero-Touch Primary & Worktree Isolation
- Ana repo (`<repo-root>`) üretim koduyla kirletilemez; tüm düzenleme, derleme ve testler izole `<worktree-path>` içinde yürütülür (`agents/{coder,surgeon,seam-architect}.md`).
- **Fallback Hiyerarşisi:** Swarm'da `workspace="share"`/`"branch"` (merge before `kill`); Brigade CLI'da `treehouse` -> native `git worktree` fallback (`~/.edge/worktrees/<repo>-<hash6>/<branch>`).
- **Coordinator Temizlik:** `finish-slice` (`--ff-only` + `git branch -d`), `abort` (`edge/aborted/...` koruma) ve `prune` komutları Coordinator tarafından yürütülür (`skills/edge-brigade/SKILL.md`).

---

## 🧭 1. AXI-First Tool Hierarchy
- **A. Tracker (`tools/tracker/`):** GitHub Issues + sub-issues (`gh-axi` -> `gh`, offline/no-remote `EDGE_TRACKER=local` -> `.edge/issues/`; uzak hata fail-fast exit `2`). Legacy `tasks-axi` & `frontier-axi` soft-deprecated (`agents/spec-writer.md`).
- **B. GitHub:** `gh-axi` -> `gh` -> `github-mcp-server`.

### 🌐 C. Visual QA & Browser
- Tek kanonik E2E ve smoke motoru `@playwright/test` + System Chrome (`CHROME_BIN`, `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`, watchable `--headed`/`--ui`, `trace: 'retain-on-failure'`); 6-tetikleyici E2E triyajı `brigade triage-e2e` ile yapılır (`agents/qa-engineer.md`, `agents/spec-writer.md`).
- `chrome-devtools-axi` / `chrome-devtools-mcp` yalnızca isteğe bağlı ad-hoc görsel/Fiber/Lighthouse incelemesi içindir; eski gömülü otomasyon runner'ları emekliye ayrılmıştır.

---

## 📖 2. Standards & Grilling
- İşe başlamadan proje kökünde `coding_standards.md`, `CONTEXT.md` ve `.agents/rules/` okunur; mevcut kurallara harfiyen uyulur.
- Eksik standart veya sözlük uydurulmaz; `/grill-me` veya `/grill-with-docs` ile netleştirilir.

---

## 📚 3. Playbook Routing
- Ontoloji: [`rules/context-system.md`](rules/context-system.md) | Refaktör: [`rules/refactor.md`](rules/refactor.md) | Feature: [`rules/feature.md`](rules/feature.md)
- Oturum: [`rules/playbooks/pause-safely.md`](rules/playbooks/pause-safely.md) | [`rules/playbooks/session-pickup.md`](rules/playbooks/session-pickup.md) | [`rules/playbooks/swarm-vs-brigade.md`](rules/playbooks/swarm-vs-brigade.md)
- Hillclimb: [`rules/playbooks/hillclimb.md`](rules/playbooks/hillclimb.md) | İlkeler: [`skills/edge-principles/SKILL.md`](skills/edge-principles/SKILL.md)
- Yerel İstasyon Katmanı: Varsa `.edge/stations/<role>.md` okunur (`/edge-distill` ile damıtılır).

---

## 🧭 4. Suggested Skills Protocol
- Aktif becerinin frontmatter `suggested_skills` listesindeki veya atıf yapılan tüm bağımlı becerilerin `SKILL.md` dosyaları dispatch öncesi derhal okunup içselleştirilir.
