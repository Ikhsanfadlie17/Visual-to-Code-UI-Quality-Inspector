# SketchLens Studio — Visual-to-Code & UI Quality Inspector Agent

An AI Engineering portfolio project that separates **layout fidelity** from **visual polish** using a multi-model OpenAI-compatible pipeline and deterministic browser verification (**Playwright**).

## What It Solves

Small local Vision-Language Models (such as `qwen3.5:9b` on an 8 GB VRAM GPU) struggle when asked to build complete dashboards one-shot — often producing broken layouts, poor contrast, or generic AI slop. **SketchLens Studio** fixes this with two structured workflows:

1. **Sketch → UI (Paper-Faithful Baseline + Multi-Model Polish):**
   - Upload a photo of a hand-drawn UI sketch (e.g., a dashboard on paper).
   - **Stage A (Sketch Analyzer):** Extracts a locked `blueprint.json` capturing every region, role, position, and label.
   - **Stage B (Baseline Generator):** Builds a standalone HTML + Tailwind (+ Chart.js) baseline with `data-blueprint-id` markers faithfully matching the sketch.
   - **Stage C (UI Quality Inspector):** Renders the UI in real headless Chromium (`1440×900` desktop & `375×812` mobile), measures **Structural Fidelity (35%)**, **Layout/Overflow & Console Health (25%)**, **WCAG AA Contrast & Accessibility (20%)**, and **VLM Visual Alignment (20%)**.
   - **Stage D (Polish with Another AI):** Send the baseline, Inspector findings, and `ui-ux-pro-max` design system tokens to any stronger AI model (Gemini, OpenRouter, or another Ollama model — with automatic text-only fallback) to upgrade visual polish while locking the Blueprint layout, then re-inspect with the **same Fixed Judge** for apples-to-apples *Before vs After* scoring and **Structural Drift Detection**.

2. **Audit & Revise Existing UI (HTML Code or UI Screenshot):**
   - Paste/upload any existing HTML page **or** upload a UI screenshot (`JPG`/`PNG`/`WebP`).
   - For HTML: Playwright + VLM audits Layout/Runtime (35%), WCAG Accessibility (35%), and Visual/UX Quality (30%) and generates concrete **Actionable Recommendations**.
   - For UI Screenshots: Vision AI audits hierarchy, spacing, readability, and contrast, producing concrete **Actionable Recommendations** — then clicking **Revise Automatically with AI** generates the upgraded HTML and runs the full Playwright + VLM audit *Before vs After*.

3. **One-Click Framework Export:**
   - **Next.js (`app/page.tsx`):** Converts the latest verified HTML into a TypeScript Client Component (`"use client";`, `useState`, `chart.js/auto`, Tailwind CSS).
   - **Google Apps Script (`.zip`):** Exports a ready-to-deploy `HtmlService` project folder (`appsscript.json`, `Code.gs` with `doGet()`/`include()`/`getDashboardData()`, `index.html`, `styles.html`, `scripts.html` with dual-mode `google.script.run` loader, and `README_GAS.md`).

## Quickstart (Windows / Local)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\playwright install chromium
copy .env.example .env
.venv\Scripts\uvicorn app.main:app --reload
```

Open `http://localhost:8000` in your browser.

### Default Local Model (Ollama)
Works out of the box with Ollama (`http://localhost:11434/v1`, e.g., `qwen3.5:9b` with built-in vision), and supports switching to `unsloth/Qwen4-35B-A3B-GGUF`, `gemma-4-12b-it-GGUF`, Google Gemini OpenAI-compatible API, or OpenRouter without changing code.

## Running Tests

```powershell
.venv\Scripts\pytest -v
```
