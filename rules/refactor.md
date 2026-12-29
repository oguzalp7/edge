# 🧬 Refactoring Domain Protocol & Safety Manual

Bu doküman, otonom ve yarı-otonom refaktör görevlerini icra eden tüm alt-ajanlar (`SURGEON`, `EXAMINER`) için operasyonel rehberdir.

---

## 🎯 Temel Misyon

* **Girdi:** `.edge/ledger/core.json` veya `.edge/ledger/ui.json` defterindeki bilet.
* **Amaç:** Davranışı milimetrik olarak koruyarak, monolitik ve sızıntılı kodları temiz katmanlara ayrıştırmak veya tekrar eden UI yapılarını merkezi primitiflere toplamak.
* **Çıktı:** `MigrationGate`, `Max CC Non-Regression` (maksimum döngüsel karmaşıklık kötüleşmemesi) ve `Layer Leakage Gate` (katman sızıntısı kontrolü) kapılarından geçmiş, testleri yeşil, `gate.py` onaylı atomik git commit.

---

## 🛑 Altın Kurallar (Non-Negotiable)

0. **Zorunlu İzole Worktree İzolasyonu (Zero-Touch Primary Invariant):**
   * `SURGEON` ameliyata başlamadan önce İSTİSNASIZ olarak izole bir worktree kiralanır (`brigade start-slice <repo> --name <slice> --track <core|ui>` — `treehouse` birincil veya cross-OS native `git worktree` fallback).
   * Ana repo çalışma kopyasında (`<repo_path>`) doğrudan kod düzenlenemez; tüm ameliyat kiralık worktree (`~/.edge/worktrees/<repo>-<hash6>/<branch>` veya Treehouse slotu) içinde icra edilir.
   * Doğrulama tamamlandığında `python3 tools/brigade/cli.py finish-slice <repo>` ile ana depodaki aktif entegrasyon dalına (Stack Profile `integration` dalı, varsayılan `main`) fast-forward (`git merge --ff-only`) birleştirilir ve worktree havuza iade edilir.

1. **Davranış Değiştirme Yasağı:**
   * Bir fonksiyonun dönüş tipini, parametre sırasını veya dışarıya verdiği cevabı bozamazsın.
   * `if (x)` kontrolünü keyfine göre kaldıramazsın veya değiştiremezsin.
2. **Karakterizasyon ve Regresyon Koruması:**
   * Ameliyata başlamadan önce testleri veya derleyici kontrollerini çalıştır.
   * Testler ve aktif Stack Profile'ın tip/derleme kontrolü (`typecheck`) yeşil olmadan tek satır iş kodu değiştirilemez.
3. **İçten Dışa Adım (Inside-Out):**
   * **Core Track:** Önce domain repository ve saf iş mantığı ayrıştırılır, ardından giriş/kontrolcü katmanı ince bir orkestratöre dönüştürülür (aktif Stack Profile varsa `profiles/<id>/PLAYBOOK.md` uygulanır).
   * **UI Track:** Önce merkezi UI primitifleri (Stack Profile `ui_globs` katmanı) oluşturulur, ardından tekrarlayan ham arayüz blokları bu bileşene taşınarak sığ sarmalayıcılar (`Zero-Wrapper`) silinir.
4. **Deterministik Mimari Kapılar (`MigrationGate`, `Max CC Non-Regression`, `Layer Leakage`):**
   * **`MigrationGate`:** Refaktör sırasında aktif Stack Profile'da tanımlanan şema ve migrasyon dosyalarına (`schema_globs`, `migration_globs`) kesinlikle dokunulmaz.
   * **`Max CC Non-Regression`:** Yapay satır sayısı küçültme (`ΔSLOC < 0`) zorunluluğu uygulanmaz; temiz arayüz ve katman ayrıştırmaları toplam satır sayısını artırabilir. Bunun yerine mevcut dosyalarda maksimum döngüsel karmaşıklık (`Max CC`) kötüleşemez (`after_max_cc <= max(before_max_cc, 10)`) ve yeni üretim dosyalarında `Max CC <= 10` tavanı korunur.
   * **`Layer Leakage Gate`:** Aktif Stack Profile'ın giriş/aksiyon dosyalarında (`action_globs`) doğrudan DB/veri erişimi sızıntısı artamaz (`after_leaks <= before_leaks`) ve yeni giriş dosyalarında `0` olmalıdır.
5. **Tip Güvenliği ve Standart Uyumu:**
   * Projenin `coding_standards.md` dosyasına riayet edilir; `any` veya gevşek tip kaçamakları yasaktır.
6. **Kapı Kontrolü ve 4-Mühürlü `RefactorReceipt` (Gate & Receipt):**
   * Refaktör bileti `brigade create-refactor-ticket` veya `radar export-tasks --parent-issue <P>` ile `target_repo/.edge/tickets/refactor/<slug>.md` ve `tools/tracker` üzerinde (`status:ready`, `--no-sync-tasks` ile atlanabilir; `tasks-axi`/`frontier-axi` soft-deprecated) oluşturulur.
   * Değişiklik bittiğinde `python3 tools/gate.py <repo> --format json` (eksik analizörlerde `null`, asla `0` değil) ve görsel regresyon kontrolleri (UI için `<= 0.15%`) 0 exit code ile geçmelidir.
   * `brigade advance` (`GATE -> REVIEW -> STAGING`) veya `brigade seal-refactor` ile `(commit_sha, changed_files_hash)` bağlı 4-mühürlü `RefactorReceipt` (`.edge/receipts/refactor/<slug>.{json,md}`) üretilir; `examiner_cid != surgeon_cid` nötrlüğü zorunludur.
   * `brigade finish-slice <repo> --pr` One-Way Door tetikleyicilerini (export API kırılması, auth segmentleri, `>15` dosya veya `>500` satır) açık tutar; PR gövdesinde `Closes #<C>` bağlanır ve Two-Way Door auto-merge kuyruklandığında `AWAITING_MERGE` durumuna geçip `brigade confirm-merge <repo>` ile `status:done` + issue close + `IDLE` dönüşü tamamlanır.

---

## 🧩 Recipe 2 Upgrades (Contract-Pinned Refactor)

Refaktör için tek kanonik SSOT bu dosyadır (`rules/playbooks/hillclimb.md` yalnızca tek-metrikli optimizasyon içindir). İlkeler: [`skills/edge-principles/SKILL.md`](../skills/edge-principles/SKILL.md).

- **2-Edit Behavior Pin ([`boundary-and-behavior-tests.md`](../skills/edge-principles/references/boundary-and-behavior-tests.md)):** Karakterizasyon testi davranış bozulduğunda **FAIL**, iç yapı yeniden düzenlenip davranış korunduğunda **PASS** vermelidir.
- **2-Shape `architect` Sketch:** Sınırlar boyunca iki farklı tasarım şekli çiz; tek durum sahibi (1 owner per state) ve en az çağıran bilgisi (least caller knowledge) ilkesiyle seçim yap.
- **`subtract-before-you-add` & `migrate-callers-then-delete-legacy-apis`:** İlk adımda ölü kod/tek-çağıranlı sarmalayıcıları sil; tüm çağıranları taşıyıp eski API'yi aynı dalgada kaldır (sıfır uyumluluk shim'i — [`subtract-and-laziness.md`](../skills/edge-principles/references/subtract-and-laziness.md), [`migrate-then-delete.md`](../skills/edge-principles/references/migrate-then-delete.md)).
- **`build-the-lever`:** 3+ dosyada tekrarlayan mekanik dönüşümde önce 1 birimi elle yap, küçük tekrar çalıştırılabilir script/codemod yaz, birim 1 üzerinde kanıtla ve kalanlara uygula ([`build-the-lever.md`](../skills/edge-principles/references/build-the-lever.md)).
- **`laziness-protocol`:** Ölçülebilir kazanç veya yapısal sadeleşme sağlamayan spekülatif dokunuşları anında geri al.
- **Human-Centered Structural Reader-Load:** Duvar saati süresi tahminleri yasaktır; yalnızca **Hop Delta (`<= 0`)** ve **Mutable State Scope Delta (`<= 0`)** (`pure return > local > field > module > global`) ile değerlendir ([`reader-load.md`](../skills/edge-principles/references/reader-load.md)).
- **Blast-Radius Proof Ladder:** `grep` tek başına yeterli değildir; DB/wire/hydration/tüketici etkilerini incele ve tek kritik güvenlik gerçeğini `>= Level 3–4` kanıtla ([`blast-radius.md`](../skills/edge-principles/references/blast-radius.md)).
