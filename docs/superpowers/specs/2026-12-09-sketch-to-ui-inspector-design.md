# PRD & Design Document: Sketch-to-UI & Quality Inspector Agent

**Tanggal:** 2026-12-09  
**Status:** Draft (Menunggu Review & Persetujuan)  
**Target Workspace:** `Project-AI (Qwen)`

---

## 1. Intent & Why

Proyek ini adalah portofolio **AI Engineer** yang menyelesaikan masalah nyata pada model vision-language lokal berukuran kecil (seperti `qwen3.5:9b` di RTX 4060 8 GB): saat diminta membuat UI/dashboard secara *one-shot*, hasilnya sering berantakan (*AI slop*), tidak terverifikasi, dan jauh dari ekspektasi visual.

Alih-alih menggantungkan segalanya pada satu prompt besar, sistem ini memisahkan **struktur layout** dari **estetika visual**:
1. Pengguna menggambar sketsa UI (misalnya dashboard) di atas kertas lalu memfotonya.
2. Sistem mengekstrak **Layout Blueprint (JSON)** dan membangun **kode UI Baseline** yang susunannya **setia 100% pada sketsa kertas**.
3. Sistem secara otomatis merender hasil kode di browser asli (Playwright) dan menjalankan **UI Quality Inspector** (cek deterministik DOM/WCAG/overflow + cek kesesuaian visual VLM).
4. Jika tampilan baseline masih kasar/jelek, pengguna dapat meminta **AI lain (Refiner Model)** untuk memperbagus estetika (warna, tipografi, spacing, komponen) **tanpa merusak struktur baseline dari sketsa kertas**, lalu melihat perbandingan skor *Before vs After*.

---

## 2. Goals, Non-Goals, & Anti-Goals

### Goals
- **Sketch-to-Baseline Fidelity:** Mengubah foto sketsa UI di kertas menjadi `blueprint.json` terstruktur dan 1 file mandiri `baseline.html` (HTML + Tailwind CSS + Chart.js/SVG via CDN) yang memetakan setiap komponen utama pada sketsa dengan atribut `data-blueprint-id`.
- **Automated Objective + Visual Inspection:** Merender HTML hasil generate via Playwright pada viewport Desktop (`1440×900`) dan Mobile (`375×812`), lalu menghasilkan **Skor Kualitas UI (0–100)** berbasis bukti nyata:
  - *Structural Fidelity (35%):* Kelengkapan `data-blueprint-id` terhadap Blueprint JSON (tidak ada ID wajib yang hilang/ekstra) **serta** kestabilan urutan spasial relatif (perbandingan *bounding box* top/left elemen utama pada `polished.html` terhadap `baseline.html`).
  - *Layout & Runtime Health (25%):* Bebas error console/JS dan bebas *horizontal overflow* di desktop maupun mobile.
  - *Accessibility / WCAG (20%):* Rasio kontras teks (WCAG AA ≥ 4.5:1 teks normal, ≥ 3:1 teks besar), label/aria dasar, dan kelengkapan `alt`.
  - *Visual Alignment VLM (20%):* Evaluasi multimodal membandingkan foto sketsa kertas vs screenshot hasil render.
- **Multi-Model Polish ("Perbagus dengan AI Lain"):** Pengguna dapat memanggil model/provider berbeda (OpenAI-compatible: Ollama lokal lain, Gemini API, OpenRouter, Qwen Cloud, atau endpoint kustom) untuk memperbagus `baseline.html` menggunakan panduan *design system* (`ui-ux-pro-max`), dengan **Blueprint JSON dikunci** agar layout tidak berubah.
- **Before vs After Proof:** Setiap hasil Polish otomatis di-inspect ulang oleh Inspector yang sama sehingga pengguna/recruiter melihat perbandingan visual *Sketsa | Baseline | Polished* beserta perubahan skor kualitas dan latensi.
- **Audit & Revise Existing UI (Mode 2):** Pengguna juga dapat menempelkan/mengunggah kode HTML yang sudah jadi → Playwright merender & Inspector menghasilkan **Skor Kualitas (0–100)** (Layout/Runtime 35% + Aksesibilitas/WCAG 35% + Visual/UX Critique 30%) beserta **daftar rekomendasi perbaikan konkret**, lalu pengguna bisa klik **Revisi dengan AI** memakai Refiner + Re-Inspect *Before vs After*.
- **Polished Local Web Studio:** Antarmuka 1 halaman di browser yang bersih, responsif, dan aksesibel (mengikuti standar `ui-ux-pro-max`) dengan 2 tab input (*Sketch → UI* dan *Audit & Revise UI*) serta tombol Copy & Download HTML.

### Non-Goals
- Tidak ada sistem autentikasi, akun pengguna, atau database relasional (cukup penyimpanan artefak lokal per run).
- Tidak men-generate proyek multi-file React/Next.js, bundler frontend, atau backend API untuk dashboard hasil generate.
- Tidak menyediakan kanvas drag-and-drop manual untuk mengedit UI.
- Tidak mencakup *fine-tuning* model atau deployment produksi multi-tenant.

### Anti-Goals (Dianggap Gagal Meski Teknisnya Jalan)
- **Structural Drift saat Polish:** Refiner AI menghapus, menambah, atau mengacak posisi komponen utama dari sketsa kertas.
- **Skor Palsu:** Skor kualitas hanya karangan teks LLM tanpa pengecekan DOM/browser nyata.
- **OOM / Hang di Hardware Lokal:** Gambar beresolusi besar atau browser Playwright yang tidak ditutup menyebabkan crash di laptop 16 GB RAM / RTX 4060 8 GB VRAM.
- **Studio UI Asal-Asalan:** Halaman aplikasi *UI Quality Inspector* sendiri memiliki kontras buruk, overflow mobile, atau tampilan generik.

---

## 3. Constraints & Target Environment

- **Hardware Lokal Dev:** Windows, RAM 16 GB, NVIDIA RTX 4060 Laptop (8 GB VRAM).
- **Runtime Terpasang:** Python 3.13, Node.js, Ollama (`qwen3.5:9b` dengan dukungan `vision`, `tools`, `thinking`, 256K context; dan `qwen3.5:4b`).
- **Model Provider Agnostic:** Semua panggilan LLM menggunakan klien **OpenAI-compatible** (`openai` Python SDK) agar mudah berganti antara Ollama lokal (`http://localhost:11434/v1`), Unsloth/`llama.cpp` (`Qwen4-35B-A3B-GGUF`), Gemini OpenAI-compatible API, atau OpenRouter.
- **Keamanan & Privasi:**
  - API key provider eksternal dibaca dari `.env` (masuk `.gitignore`) atau dikirim per-request dari UI tanpa pernah disimpan ke disk atau dicetak di log.
  - Live preview HTML hasil generate dirender di `<iframe sandbox="allow-scripts">` (tanpa `allow-same-origin`) untuk mencegah akses ke halaman Studio.
- **Efisiensi VRAM:** Foto sketsa yang diunggah di-resize ke maksimal `1280px` pada sisi terpanjang sebelum dikirim ke VLM.

---

## 4. Approaches Considered

| Opsi | Ringkasan | Trade-off | Keputusan |
|---|---|---|---|
| **Opsi 1: Python FastAPI + Vanilla Web Studio + Playwright Python** | 1 server Python menjalankan seluruh pipeline AI + Playwright inspector, sekaligus melayani 1 halaman Web Studio (HTML/Tailwind/JS). | Paling ringkas (1 proses, tanpa build step frontend, ekosistem Python standar AI Engineer). UI studio tanpa React, cukup untuk 1 halaman studio. | **Dipilih oleh user** |
| **Opsi 2: Next.js Fullstack + Playwright Node** | Frontend React + API Routes di TypeScript dengan Playwright Node. | Lebih mudah dikembangkan jadi SaaS multi-halaman, tapi menambah overhead build/TS dan kurang menonjolkan stack Python AI Engineering. | Ditolak |
| **Opsi 3: Gradio / Streamlit + Playwright Python** | UI instan memakai komponen bawaan Gradio/Streamlit. | Tercepat dibuat, tetapi tampilan kaku/generik — bertentangan dengan nilai jual *UI Quality Inspector* dan `ui-ux-pro-max`. | Ditolak |

---

## 5. User Flow & Functional Specification

### 5.1 Alur Utama Pengguna
1. **Buka Studio Lokal (`http://localhost:8000`)**
   - Pengaturan default langsung siap pakai untuk Baseline: Ollama lokal (`http://localhost:11434/v1`, model `qwen3.5:9b`).
   - Tersedia panel konfigurasi ringan untuk **Baseline Model** dan **Polish (Refiner) Model** (Base URL, Model Name, API Key opsional untuk provider eksternal).
2. **Upload Sketsa Kertas**
   - Upload foto sketsa (`JPG`/`PNG`/`WebP`, batas ukuran 10 MB) + input opsional catatan singkat (contoh: *"Dashboard monitoring penjualan, ada 4 KPI di atas dan grafik garis di tengah"*).
3. **Jalankan Tahap 1 — Generate Baseline & Inspect**
   - **Stage A — Sketch Analyzer:** VLM membaca foto sketsa (yang sudah di-resize ≤ 1280px) dan menghasilkan `blueprint.json` tervalidasi Pydantic (`page_title`, `layout_type`, `regions[]` berisi `id`, `role`, `position`, `label`, `description`).
   - **Stage B — Baseline Code Generator:** Model menghasilkan 1 file mandiri `baseline.html` (Tailwind CSS CDN, Chart.js CDN bila ada grafik, ikon SVG inline) dengan aturan keras: setiap elemen pada `blueprint.json` wajib hadir dengan atribut `data-blueprint-id="<id>"`.
   - **Stage C — Auto UI Quality Inspector:** Playwright merender `baseline.html` di `1440×900` dan `375×812`, menangkap screenshot, menjalankan cek deterministik (coverage `data-blueprint-id`, error console/pageerror, horizontal overflow, kontras WCAG AA, aksesibilitas dasar), lalu memanggil VLM untuk mengevaluasi kesesuaian visual sketsa vs render desktop.
4. **Review Hasil Baseline**
   - Studio menampilkan secara berdampingan: **Foto Sketsa**, **Live Preview (`iframe`)** (toggle Desktop/Mobile), **Blueprint JSON**, **Kode HTML**, dan **Panel Laporan Inspeksi** (Skor 0–100 + breakdown 4 kategori + daftar temuan spesifik).
5. **Jalankan Tahap 2 — Polish dengan AI Lain (Opsional / On-Demand)**
   - User memilih preset gaya opsional (misal *Clean SaaS*, *Executive Slate*, *Minimal Editorial*) dan konfigurasi **Polish Model** (misal Gemini / OpenRouter / model lokal lain), lalu klik **"Polish dengan AI Lain"**.
   - **Refiner Agent** menerima: `blueprint.json` (dikunci), `baseline.html` (selalu berawal dari `baseline.html` agar perbandingan A/B antar model/gaya tetap bersih dan tidak terakumulasi drift), screenshot render baseline (jika Refiner mendukung vision), daftar issue dari Inspector, serta ringkasan token/aturan *design system* (`ui-ux-pro-max`).
   - **Dukungan Model Refiner Text-Only:** Jika model Refiner yang dipilih tidak mendukung input gambar (misal mengembalikan HTTP 400 / flag `send_image=false`), backend otomatis melakukan *fallback* mengirim teks saja (`blueprint.json` + `baseline.html` + laporan DOM/Visual Inspector).
   - **Auto Re-Inspect (Fixed Judge):** `polished.html` langsung diuji ulang oleh **Inspector & VLM Judge yang sama dengan tahap Baseline** (bukan dinilai oleh model Refiner sendiri) agar skor *Before vs After* objektif dan tetap bekerja meski Refiner berupa model *text-only*. Jika ada `data-blueprint-id` yang hilang/ekstra atau urutan posisi relatif bergeser jauh, sistem menurunkan skor Struktur dan menampilkan **Structural Drift Warning** (tanpa auto-retry tersembunyi).
   - Studio menampilkan perbandingan **Baseline vs Polished** (preview, screenshot, dan delta skor kualitas) + tombol **Copy HTML** dan **Download HTML**. Klik Polish ulang akan mengganti slot `polished` terbaru pada run tersebut.

### 5.2 API Endpoints (Backend FastAPI — *Proposal Builder/AI*)
- `GET /` — Menyajikan halaman Studio (`static/index.html`).
- `GET /api/health` — Status server + cek singkat konektivitas Ollama lokal & ketersediaan Chromium Playwright.
- `POST /api/runs/baseline` — Multipart (`image`, `notes`, `provider_config` JSON) → menjalankan Stage A + B + C (Mode 1 Sketch), menyimpan artefak ke `runs/<run_id>/`, mengembalikan `RunResult`.
- `POST /api/runs/audit` — JSON (`html`, `notes`, `provider_config` opsional) → menjalankan Playwright + VLM Inspector pada HTML yang sudah jadi (Mode 2 Audit), menghasilkan skor + `recommendations[]`, menyimpan ke `runs/<run_id>/`, mengembalikan `RunResult`.
- `POST /api/runs/{run_id}/polish` — JSON (`refiner_provider_config`, `inspector_provider_config` opsional [default ke Baseline/server config], `style_preset`, `extra_instructions`) → menjalankan Refiner/Reviser dari `baseline.html` (baik Mode Sketch dengan Blueprint terkunci maupun Mode Audit dengan rekomendasi perbaikan) + Re-Inspect dengan Fixed Judge, menimpa slot `polished` pada run tersebut, dan mengembalikan `RunResult` terbaru.
- `GET /api/runs/{run_id}` & `GET /api/runs/{run_id}/artifacts/{filename}` — Mengambil metadata run dan file statis (sketsa, screenshot, HTML) secara aman (dengan validasi path).

### 5.3 Penanganan Error & Edge Cases
- **JSON tidak valid dari model lokal:** Backend membersihkan blok markdown (` ```json `), lalu melakukan maksimal **1x auto-repair prompt** sebelum mengembalikan error terstruktur ke UI.
- **Model offline / API key salah / timeout:** Mengembalikan pesan error HTTP 502/504 yang jelas dan informatif di UI tanpa menjatuhkan server.
- **HTML hasil generate terbungkus teks/markdown:** Parser mengekstrak dokumen HTML (`<!DOCTYPE html>...</html>` atau blok ` ```html `).
- **Playwright resource cleanup:** Setiap inspeksi menggunakan `browser`/`context` dalam blok `try...finally` (atau reuse 1 browser instance dengan context per run yang selalu ditutup) agar tidak ada proses Chromium bocor di Windows.
- **CDN offline saat render Playwright:** Jika koneksi internet terputus saat render Tailwind/Chart.js CDN, Inspector mencatat *network warning* namun tetap menyelesaikan audit DOM tanpa crash.

---

## 6. Keputusan Desain (AI Calls — Silakan Koreksi Saat Review)

Keputusan berikut diambil agar ruang lingkup tetap ringkas sesuai prinsip Ponytail; ubah jika ada yang tidak cocok:
1. **Formula Skor Kualitas (0–100):** 35% Structural Fidelity (`data-blueprint-id` coverage) + 25% Layout & Console Health + 20% Accessibility/WCAG Contrast + 20% Visual Alignment (VLM).
2. **Penyimpanan Artefak Lokal:** Disimpan di folder `runs/<run_id>/` (file JSON, HTML, PNG) tanpa database SQLite/Postgres — lebih transparan dan mudah dibuka langsung untuk demo portofolio.
3. **Single-Pass Polish & Overwrite Slot:** Klik Polish selalu mengambil sumber dari `baseline.html`, berjalan 1 putaran (*single-pass*, tanpa auto-retry tersembunyi saat terjadi drift), dan menimpa slot `polished` terakhir agar perbandingan A/B antar model/gaya tetap sederhana tanpa *version tree* rumit.
4. **Fixed Judge saat Re-Inspect:** Evaluasi visual VLM saat Re-Inspect selalu memakai **Inspector/Baseline VLM** (`inspector_provider_config`, default ke server/Ollama) agar penilaian *Before vs After* adil dan tidak gagal jika model Refiner berupa *text-only*.
5. **Fallback Refiner Text-Only:** Refiner secara default mencoba mengirim screenshot baseline, namun otomatis *fallback* ke mode teks-saja jika model Refiner menolak input gambar.
6. **Deteksi Structural Drift (ID + Urutan Spasial Kasar):** Drift mengecek missing/extra `data-blueprint-id` serta pergeseran urutan bounding-box top/left elemen utama antara `baseline.html` dan `polished.html`, lalu menampilkannya sebagai **Structural Drift Warning** (warn + penalti skor, bukan memblokir hasil).
7. **Input Resize:** Maksimal `1280px` sisi terpanjang sebelum dikirim ke VLM agar hemat VRAM di RTX 4060 8 GB.
8. **Konfigurasi Provider di UI:** Disimpan hanya di memori browser (atau `.env` untuk default server), tidak pernah ditulis ke file run di disk.

---

## 7. What's Left to the Builder

- Memilih struktur modul Python minimal (`app/main.py`, `app/llm.py`, `app/pipeline.py`, `app/inspector.py`, `app/schemas.py`) dan manajemen dependency (`requirements.txt` / `.venv`).
- Menyusun prompt rinci untuk Analyzer, Baseline Generator, Visual Inspector, dan Refiner, termasuk pemetaan panduan `ui-ux-pro-max` ke *design system constraints*.
- Implementasi script evaluasi DOM/kontras WCAG di dalam `page.evaluate(...)` Playwright.
- Membangun tampilan Studio UI (`static/index.html`, `static/app.js`) menggunakan pencarian `ui-ux-pro-max --design-system` saat fase implementasi.
- Menulis unit test / self-check minimal untuk parser HTML/JSON, perhitungan skor, dan deterministik inspector pada HTML fixture.
