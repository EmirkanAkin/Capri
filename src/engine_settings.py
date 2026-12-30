"""
Capri — Çeviri motorlarının ayarları
====================================
`EngineSettings`, CapriBridge'in parçası: Çeviri motorları sayfası (API anahtarları, model seçimi, bağlantı denemesi),
Yerel modeller sayfası (indirme, silme, çalışma ortamı) ve ekran kartı hızlandırması.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional

import cloud_providers
import gpu_runtime
import providers as prov
import secrets_store
import swallowed
from engine_catalog import LOCAL_MODELS, MODEL_LABELS
from project_store import thousands
from user_errors import UserError


class EngineSettings:
    # ── Sağlayıcılar ─────────────────────────────────────────────────────────
    EXTRA_FIELDS = ("key", "model", "base_url", "region")

    @staticmethod
    def _provider_fields(cfg: Any) -> Dict[str, Any]:
        """Sağlayıcı ayarlarının arayüze giden hâli. Anahtarlar maskelidir, tamamı Python tarafında kalır. Ek
        sağlayıcıların alanları düz adlarla: deepseek_key, deepseek_model, custom_base_url…"""
        out: Dict[str, Any] = {
            "active": cfg.active_provider, "gemini_keys": [secrets_store.mask(k) for k in cfg.gemini_keys],
            "gemini_model": cfg.gemini_model, "openai_model": cfg.openai_model, "anthropic_model": cfg.anthropic_model,
            "ollama_host": cfg.ollama_host, "ollama_model": cfg.ollama_model,
            **{name: secrets_store.mask(getattr(cfg, name)) for name in ("openai_key", "anthropic_key", "deepl_key")}}
        for pid in cloud_providers.ALL:
            values = cloud_providers.extra(cfg, pid)
            for name in EngineSettings.EXTRA_FIELDS:
                value = values.get(name, "")
                out[f"{pid}_{name}"] = secrets_store.mask(value) if name == "key" else value
        return out

    @staticmethod
    def _stored_keys(cfg: Any, provider: str) -> List[str]:
        if provider == "gemini":
            return list(cfg.gemini_keys)
        if provider in cloud_providers.ALL:
            return [cloud_providers.key_of(cfg, provider)]
        return [getattr(cfg, f"{provider}_key", "")]

    @staticmethod
    def _provider_catalog() -> List[Dict[str, Any]]:
        """Arayüzdeki sağlayıcı kartları (ek bulut sağlayıcıları; ilk dördü app.js'de)."""
        items = []
        for pid, meta in cloud_providers.ALL.items():
            if pid == "custom":
                fields = [["custom_base_url", "Sunucu adresi (…/v1)", "text", "full"], ["custom_key", "API anahtarı (isteğe bağlı)", "password", ""],
                          ["custom_model", "Model", "model", ""]]
                test = "custom_base_url"
            elif pid == "azure_translator":
                fields = [["azure_translator_key", "API anahtarı", "password", ""], ["azure_translator_region", "Bölge (isteğe bağlı)", "text", ""]]
                test = "azure_translator_key"
            elif pid in cloud_providers.MT_PROVIDERS:
                fields = [[f"{pid}_key", "API anahtarı", "password", "full"]]
                test = f"{pid}_key"
            else:
                fields = [[f"{pid}_key", "API anahtarı", "password", ""], [f"{pid}_model", "Model", "model", ""]]
                test = f"{pid}_key"
            items.append({"id": pid, "short": meta["short"], "group": "cloud", "title": meta["title"], "tag": meta["tag"],
                          "desc": meta["desc"], "fields": fields, "test": test, "key_url": meta.get("key_url", ""),
                          "default_model": meta.get("model", ""), "kind": "mt" if pid in cloud_providers.MT_PROVIDERS else "chat"})
        return items

    def save_providers(self, data: Dict[str, Any]) -> Dict[str, Any]:
        cfg = prov.load_provider_config()
        for pid in cloud_providers.ALL:
            for name in EngineSettings.EXTRA_FIELDS:
                value = data.get(f"{pid}_{name}")
                if isinstance(value, str):
                    fields = cloud_providers.extra(cfg, pid)
                    fields[name] = secrets_store.unmask(value, [fields.get(name, "")]) if name == "key" else value.strip()
        keys = data.get("gemini_keys")
        if isinstance(keys, str):
            entered = [secrets_store.unmask(k, cfg.gemini_keys, n) for n, k in enumerate(keys.splitlines())]
            cfg.gemini_keys = [k for k in dict.fromkeys(entered) if k]
        for field in ("gemini_model", "openai_key", "openai_model", "anthropic_key", "anthropic_model",
                      "deepl_key", "ollama_host", "ollama_model"):
            if field in data and isinstance(data[field], str):
                setattr(cfg, field, secrets_store.unmask(data[field], [getattr(cfg, field)]))
        if data.get("active") in MODEL_LABELS:
            cfg.active_provider = data["active"]
            self._settings["model"] = data["active"]
            self._save_settings()
        prov.save_provider_config(cfg)
        return {"ok": True, "settings": self._settings, "model_notes": self._model_notes(), "providers": self._provider_fields(cfg)}

    def ollama_models(self) -> Dict[str, Any]:
        """Ollama'da kurulu modeller + önerilen çeviri modelleri (ekran kartının belleğine göre öneri)."""
        from engine_common import OLLAMA_PRESETS, ollama_family, recommended_ollama_model
        cfg = prov.load_provider_config()
        running, installed, _msg = prov.test_ollama_service(cfg.ollama_host)
        names = set(installed)
        presets = [{**p, "installed": p["model"] in names or f"{p['model']}:latest" in names} for p in OLLAMA_PRESETS]
        return {"running": running, "installed": installed, "presets": presets, "current": cfg.ollama_model,
                "family": ollama_family(cfg.ollama_model),
                "recommended": recommended_ollama_model((self._gpu or {}).get("vram_gb"))}

    def ollama_pull(self, model: str) -> bool:
        """Ollama modelini Capri içinden indirir (ilerleme çubuğuyla); bitince varsayılan Ollama modeli yapar."""
        model = (model or "").strip()
        if not model:
            return False

        def task():
            import requests
            cfg = prov.load_provider_config()
            host = (cfg.ollama_host or "http://127.0.0.1:11434").rstrip("/")
            if not prov.test_ollama_service(host)[0]:
                raise UserError("Ollama çalışmıyor. Ollama'yı kurup açtıktan sonra tekrar dene (ollama.com).")
            self._stage("download", f"{model} indiriliyor")
            self._progress_unit = "MB"
            with requests.post(f"{host}/api/pull", json={"model": model, "stream": True}, stream=True, timeout=60) as resp:
                if resp.status_code != 200:
                    raise UserError(f"Ollama indirmeyi reddetti (HTTP {resp.status_code}).")
                for raw in resp.iter_lines():
                    if not raw:
                        continue
                    event = json.loads(raw)
                    if event.get("error"):
                        raise UserError(f"Ollama: {event['error']}")
                    if event.get("total") and event.get("completed") is not None:
                        self._progress(int(event["completed"]) >> 20, max(1, int(event["total"]) >> 20))
            cfg.ollama_model = model
            prov.save_provider_config(cfg)
            self._notify("Model indirildi", f"{model} hazır ve Ollama için seçildi.", "ok", "download")
        return self._run_task("Model indirme", task)

    def gemini_models(self) -> List[str]:
        """Anahtarın erişebildiği, çeviriye uygun Gemini modelleri (hız sırasıyla)."""
        try:
            return prov.gemini_models()
        except Exception:
            swallowed.note("Gemini model listesi")
            return list(prov.GEMINI_FALLBACK_MODELS)

    def test_provider(self, provider: str, value: str = "") -> Dict[str, Any]:
        cfg = prov.load_provider_config()
        value = secrets_store.unmask(value or "", self._stored_keys(cfg, provider))
        if provider == "gemini":
            ok, _lat, msg = prov.test_gemini_connection(value or (cfg.gemini_keys[0] if cfg.gemini_keys else ""),
                                                        model=cfg.gemini_model)
        elif provider == "openai":
            ok, _lat, msg = prov.test_openai_connection(value or cfg.openai_key, model=cfg.openai_model)
        elif provider == "anthropic":
            ok, _lat, msg = prov.test_anthropic_connection(value or cfg.anthropic_key, model=cfg.anthropic_model)
        elif provider == "deepl":
            ok, _lat, msg = prov.test_deepl_connection(value or cfg.deepl_key)
        elif provider == "ollama":
            ok, models, msg = prov.test_ollama_service(value or cfg.ollama_host)
            if ok and models:
                msg += " · " + ", ".join(models[:6])
        elif provider == "local":
            import local_llm
            model_id = self._local_model_id()
            started = time.time()
            try:
                result = local_llm.translate_one(model_id, "Welcome back, traveler!", "en", self._settings["target"],
                                                 log=self._log)
                ok, msg = True, f"{local_llm.BY_ID[model_id]['label']} çalışıyor ({int((time.time() - started) * 1000)} ms): {result}"
            except Exception as error:
                ok, msg = False, str(error)
        elif provider in ("opus", "nllb"):
            status = prov.get_offline_model_status(provider)
            ok = status["is_ready"]
            msg = f"Kurulu ({status['size_mb']} MB)" if ok else f"Eksik: {', '.join(status['missing_files'][:3])}"
        elif provider in cloud_providers.ALL:
            ok, msg, models = cloud_providers.test(cfg, provider, value)
            return {"ok": ok, "msg": secrets_store.redact(msg), "models": models[:200]}
        else:
            ok, msg = False, "Bilinmeyen sağlayıcı."
        return {"ok": ok, "msg": secrets_store.redact(msg)}

    # ── Yerel modeller ───────────────────────────────────────────────────────
    def model_status(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {k: prov.get_offline_model_status(k) for k in ("opus", "nllb")}
        data["runtime"] = {"ready": gpu_runtime.ready(), "partial": gpu_runtime.partial_download(), "missing": gpu_runtime.missing(),
                           "dir": str(gpu_runtime.SITE_DIR), "ct2_ready": gpu_runtime.ct2_ready(),
                           "cublas_ready": gpu_runtime.cublas_ready(), "nvidia": bool((self._gpu or {}).get("vram_gb")),
                           "cublas_mb": gpu_runtime.CUBLAS_DOWNLOAD_MB}
        data["llm"] = self.local_models()
        return data

    def _ensure_runtime(self) -> bool:
        """PyTorch ortamı yoksa kullanıcıya ne kurulacağını söyleyip onay ister ve kurar."""
        if gpu_runtime.ready():
            return True
        cuda = gpu_runtime.driver_cuda()
        size = gpu_runtime.estimate_mb(cuda)
        kind = ("NVIDIA ekran kartın için CUDA destekli PyTorch" if cuda else "NVIDIA ekran kartı bulunamadığı için CPU sürümü PyTorch")
        if not self._ask("OPUS-MT ve NLLB için PyTorch kurulacak",
                         f"OPUS-MT ve NLLB için PyTorch ve Transformers gerekiyor. Capri, {kind} ile birlikte bunları "
                         f"resmi kaynaklardan (download.pytorch.org, pypi.org) indirip kuracak (~{thousands(size)} MB, bir kez). "
                         "Devam edilsin mi?"):
            return False
        self._status("PyTorch kuruluyor…")
        torch = gpu_runtime.install(log=self._log, progress=self._progress)
        self._notify("PyTorch kuruldu",
                     f"PyTorch {torch['version']} ({torch['variant']})" if torch else "Eksik kütüphaneler kuruldu.", "ok", "cpu")
        self._detect_gpu()
        return True

    def install_cublas(self) -> bool:
        """OPUS-MT / NLLB'yi ekran kartında çalıştırmak için NVIDIA cuBLAS (onayla, bir kez)."""
        def task():
            if gpu_runtime.cublas_ready():
                self._notify("Ekran kartı hazır", "NVIDIA cuBLAS zaten kurulu.", "ok", "cpu")
                return
            if not (self._gpu or {}).get("vram_gb"):
                raise UserError("NVIDIA ekran kartı bulunamadı; OPUS-MT ve NLLB işlemcide çalışmaya devam eder.")
            if not self._ask("Ekran kartında çalıştır",
                             f"OPUS-MT ve NLLB'nin ekran kartında çalışması için NVIDIA'nın cuBLAS kitaplığı pypi.org'dan "
                             f"indirilecek (≈{thousands(gpu_runtime.CUBLAS_DOWNLOAD_MB)} MB, bir kez). Toplu çeviri ~5 kat "
                             "hızlanır. Devam edilsin mi?"):
                return
            self._status("NVIDIA cuBLAS indiriliyor…")
            gpu_runtime.install_cublas(log=self._log, progress=self._progress)
            prov.release_offline_engines()        # işlemcide yüklü model bir sonraki çeviride ekran kartına geçer
            self._notify("Ekran kartı hazır", "OPUS-MT ve NLLB bundan sonra ekran kartında çalışır.", "ok", "cpu")
            self._ui.emit("models", self.model_status())

        return self._run_task("cuBLAS kurulumu", task)

    def install_runtime(self) -> bool:
        def task():
            if gpu_runtime.ready():
                self._notify("PyTorch hazır", "PyTorch ve Transformers zaten kurulu.", "ok", "cpu")
            try:
                self._ensure_runtime()
            finally:                  # durdurulan indirme de sayfada görünsün
                self._ui.emit("models", self.model_status())

        return self._run_task("Ortam kurulumu", task)

    def download_model(self, kind: str) -> bool:
        if kind not in ("opus", "nllb"):
            return False

        def task():
            if not gpu_runtime.ct2_ready():           # PyTorch yerine ~40 MB'lık CTranslate2 ortamı
                self._status("Çalışma ortamı kuruluyor (≈40 MB)…")
                gpu_runtime.install_ct2(log=self._log, progress=self._progress)
            status = prov.get_offline_model_status(kind)
            if status["is_ready"]:
                self._notify(f"{status['label']} hazır", f"Tüm dosyalar yerinde ({status['size_mb']} MB).", "ok", "cpu")
            else:
                self._status(f"{status['label']} indiriliyor…")
                try:
                    prov.download_offline_model(
                        kind, log=self._log,
                        progress_callback=lambda i, n, _msg: self._progress(i, n),
                    )
                except BaseException:     # yarım kalan indirme sayfada görünsün ("Sürdür")
                    self._ui.emit("models", self.model_status())
                    raise
                self._notify(f"{status['label']} indirildi", "Model kullanıma hazır.", "ok", "cpu")
            self._ui.emit("models", self.model_status())

        return self._run_task("Model indirme", task)

    def compact_model(self, kind: str) -> bool:
        """Yerel modeli fp16'ya küçültür (onay ister; eski dosya Geri Dönüşüm Kutusu'na gider)."""
        if kind not in LOCAL_MODELS:
            return False

        def task():
            status = prov.get_offline_model_status(kind)
            if status.get("compact"):
                raise UserError(f"{status['label']} zaten küçültülmüş.")
            if not self._ask("Modeli küçült", f"{status['label']} fp16'ya dönüştürülecek: boyut yarıya iner, kalite "
                             "değişmez. Eski dosya Geri Dönüşüm Kutusu'na taşınır."):
                return
            self._status(f"{status['label']} küçültülüyor…")
            result = prov.compact_offline_model(kind, log=self._log)
            if not result.get("ok"):
                raise RuntimeError(result.get("msg", "Dönüştürme başarısız."))
            self._notify(f"{status['label']} küçültüldü",
                         f"{thousands(result['old_mb'])} MB → {thousands(result['size_mb'])} MB · yükleme {result['load_before']} sn → "
                         f"{result['load_after']} sn · aynı çıktı {result['identical']}"
                         + ("" if result["recycled"] else " · eski dosya taşınamadı, elle silebilirsin"), "ok", "cpu")
            self._ui.emit("models", self.model_status())

        return self._run_task("Model küçültme", task)

    # ── Dahili yerel modeller (llama.cpp, Ollama'sız) ────────────────────────
    def _local_model_id(self, ocr: bool = False) -> str:
        """Seçili dahili model; seçilmemişse kurulu en iyi model, o da yoksa ekran kartına göre önerilen. Ekran çevirisinde
        (tek satır) küçük bir çeviri modeli kuruluysa o kullanılır: tek satırda ~0,1 sn."""
        import local_llm
        if ocr:   # tek satır: en hızlı küçük çeviri modelleri, iyiden kötüye (~0,1 sn)
            fast = next((m for m in ("hymt3-1.8b", "milmmt-4b", "hymt2-1.8b") if m in local_llm.BY_ID and local_llm.model_installed(m)), None)
            if fast:
                return fast
        chosen = self._settings.get("local_model")
        if chosen in local_llm.BY_ID:
            return chosen
        installed = sorted((m for m in local_llm.CATALOG if local_llm.model_installed(m["id"])), key=local_llm.score, reverse=True)
        return installed[0]["id"] if installed else local_llm.recommend((self._gpu or {}).get("vram_gb"))["model"]

    def _vram_gb(self) -> Optional[float]:
        """Ekran kartı belleği. Açılıştaki tespit arka planda sürüyorsa beklemeden doğrudan okunur (~50 ms); yoksa
        12 GB'lık karta hafif model önerilirdi."""
        vram = (self._gpu or {}).get("vram_gb")
        if vram is None and (self._gpu or {}).get("name") == "Algılanıyor…":
            card = gpu_runtime.nvidia_info()
            vram = float(re.sub(r"[^\d.]", "", card["memory"]) or 0) if card else None
        return vram

    def _llm_model(self, cfg: Any) -> str:
        """Ollama ya da dahili motor için model adı (motorlara ollama_model parametresiyle gider)."""
        return self._local_model_id() if self._settings["model"] == "local" else cfg.ollama_model

    def local_models(self) -> Dict[str, Any]:
        import local_llm
        vram = self._vram_gb()
        classic = {k: prov.get_offline_model_status(k) for k in ("opus", "nllb")}
        data = local_llm.status(vram, classic_ready={k: bool(st.get("is_ready")) for k, st in classic.items()},
                                classic_partial={k: st.get("partial", 0) for k, st in classic.items()})
        data["selected"] = self._local_model_id()
        data["vram_gb"] = vram
        return data

    def download_local_model(self, model_id: str) -> bool:
        """Dahili modeli (gerekirse önce 37 MB'lık llama.cpp çalışma ortamını) indirir ve SHA-256 ile doğrular."""
        import local_llm
        if model_id not in local_llm.BY_ID:
            return False
        spec = local_llm.BY_ID[model_id]

        def task():
            try:
                if local_llm.server_exe() is None:
                    self._stage("download", "Yerel model ortamı (llama.cpp) indiriliyor")
                    self._progress_unit = "MB"
                    local_llm.install_runtime(local_llm.DEFAULT_RUNTIME, lambda d, t: self._progress(d >> 20, max(1, t >> 20)),
                                              self._cancel, self._log)
                self._stage("download", f"{spec['label']} indiriliyor")
                self._progress_unit = "MB"
                local_llm.install_model(model_id, lambda d, t: self._progress(d >> 20, max(1, t >> 20)), self._cancel, self._log)
                if not local_llm.model_installed(self._settings.get("local_model") or ""):
                    self._settings["local_model"] = model_id
                    self._save_settings()
            finally:                  # durdurulan indirme de sayfada görünsün ("Sürdür")
                self._ui.emit("models", self.model_status())
            self._notify("Yerel model hazır", f"{spec['label']} indirildi. Kullanmak için Çeviri motorları → Yerel model.",
                         "ok", "cpu")
        return self._run_task("Model indirme", task)

    def remove_local_model(self, model_id: str) -> Dict[str, Any]:
        import local_llm
        if model_id in ("opus", "nllb"):
            prov.remove_partial_model(model_id)
        elif model_id == "torch":
            gpu_runtime.remove_partial_download()
            self._ui.emit("models", self.model_status())
        elif model_id in local_llm.BY_ID:
            local_llm.remove_model(model_id)
            if self._settings.get("local_model") == model_id:
                self._settings["local_model"] = None
                self._save_settings()
        return self.local_models()

    # ── GPU hızlandırma ──────────────────────────────────────────────────────
    def optimize_gpu(self, preload: bool = True, silent: bool = False) -> Dict[str, Any]:
        """
        CUDA'yı çeviriye hazırlar:
        1) Sürücü bağlamını ve cuBLAS çekirdeklerini önceden başlatır (ilk çevirideki 1-3 sn gecikme kalkar),
        2) TF32 ve cuDNN benchmark'ı açar (RTX 30/40/50 serisinde matris işlemleri hızlanır),
        3) Kullanılmayan VRAM önbelleğini boşaltır (bellek yetmedi hatalarını azaltır),
        4) Seçili yerel modeli (OPUS/NLLB) VRAM'e önceden yükler (önizleme ve OCR anında çevirir).
        """
        with self._gpu_lock:
            try:
                import torch
            except Exception:        # kurulu değil ya da yüklenemiyor: kullanıcıya söylenir
                return {"ok": False, "msg": "PyTorch kurulu değil."}
            if not torch.cuda.is_available():
                result = {"ok": False, "msg": "CUDA bulunamadı; yerel modeller CPU'da çalışır."}
                self._ui.emit("gpu_opt", result)
                return result
            t0 = time.perf_counter()
            torch.backends.cuda.matmul.allow_tf32 = True
            torch.backends.cudnn.allow_tf32 = True
            torch.backends.cudnn.benchmark = True
            torch.cuda.empty_cache()
            x = torch.randn(2048, 2048, device="cuda", dtype=torch.float16)
            (x @ x).sum().item()
            init_ms = (time.perf_counter() - t0) * 1000
            t1 = time.perf_counter()
            for _ in range(20):
                y = x @ x
            torch.cuda.synchronize()
            warm_ms = (time.perf_counter() - t1) * 1000 / 20
            del x, y
            torch.cuda.empty_cache()
            free, total = torch.cuda.mem_get_info()
            result: Dict[str, Any] = {
                "ok": True, "name": torch.cuda.get_device_name(0), "time": time.time(),
                "init_ms": round(init_ms), "warm_ms": round(warm_ms, 2),
                "tflops": round(2 * 2048 ** 3 / (warm_ms / 1000) / 1e12, 1),
                "vram_total": round(total / 1024 ** 3, 1), "vram_free": round(free / 1024 ** 3, 1),
                "tf32": True, "preload": None,
            }
            model = self._ocr_model() if self._ocr_model() in LOCAL_MODELS else self._settings["model"]
            if preload and model in LOCAL_MODELS and prov.get_offline_model_status(model)["is_ready"]:
                t2 = time.perf_counter()
                prov.translate_single_text("Ready.", model, log=self._log)
                result["preload"] = MODEL_LABELS[model]
                result["preload_ms"] = round((time.perf_counter() - t2) * 1000)
                result["vram_free"] = round(torch.cuda.mem_get_info()[0] / 1024 ** 3, 1)
            self._gpu_opt = result
        self._ui.emit("gpu_opt", result)
        if not silent:
            extra = f" · {result['preload']} VRAM'e yüklendi" if result.get("preload") else ""
            self._notify("GPU hazırlandı", f"{result['name']} · {result['tflops']} TFLOPS (FP16) · "
                         f"{result['vram_free']}/{result['vram_total']} GB boş{extra}", "ok", "cpu")
        return result
