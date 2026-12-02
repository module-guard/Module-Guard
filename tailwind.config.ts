import type { Config } from "tailwindcss";

// 토큰 이름은 pen.dev 변수와 같다(HANDOFF §3). 같은 값이 globals.css 의 CSS 변수에도 있다.
// Tailwind 의 투명도(bg-navy/35)는 var() 색에 적용되지 않으므로 여기에는 값을 그대로 둔다.
const T: Record<string, string> = {"brand": "#6d5dfb", "brand-strong": "#5b49e8", "brand-soft": "#eeebff", "brand-text": "#5443db", "navy": "#15234a", "canvas": "#f7f8fc", "surface": "#ffffff", "line": "#e7e9f2", "line-strong": "#cbd2e1", "text": "#15234a", "text-2": "#475569", "text-3": "#5b677a", "on-brand": "#ffffff", "code-bg": "#0f1730", "code-text": "#e6e9f5", "sev-critical": "#dc2626", "sev-critical-bg": "#fef2f2", "sev-critical-fg": "#b91c1c", "sev-high": "#ea580c", "sev-high-bg": "#fff7ed", "sev-high-fg": "#c2410c", "sev-medium": "#d97706", "sev-medium-bg": "#fffbeb", "sev-medium-fg": "#92400e", "sev-low": "#2563eb", "sev-low-bg": "#eff6ff", "sev-low-fg": "#1d4ed8", "sev-info": "#64748b", "sev-info-bg": "#f1f5f9", "sev-info-fg": "#475569", "sev-unknown-fg": "#475569", "sev-unknown-a": "#e2e8f0", "sev-unknown-b": "#f8fafc", "ok": "#059669", "ok-bg": "#ecfdf5", "ok-fg": "#047857", "progress": "#6d5dfb"};
const v = (name: string) => T[name];
const sev = (k: string) => ({
  DEFAULT: v(`sev-${k}`),
  bg: v(`sev-${k}-bg`),
  fg: v(`sev-${k}-fg`),
});

export default {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        brand: { DEFAULT: v("brand"), strong: v("brand-strong"), soft: v("brand-soft"), text: v("brand-text") },
        navy: v("navy"),
        canvas: v("canvas"),
        surface: v("surface"),
        line: { DEFAULT: v("line"), strong: v("line-strong") },
        ink: { DEFAULT: v("text"), 2: v("text-2"), 3: v("text-3") },
        "code-bg": v("code-bg"),
        "code-text": v("code-text"),
        sev: {
          critical: sev("critical"),
          high: sev("high"),
          medium: sev("medium"),
          low: sev("low"),
          info: sev("info"),
        },
        ok: { DEFAULT: v("ok"), bg: v("ok-bg"), fg: v("ok-fg") },
      },
      fontFamily: {
        sans: ["var(--font-inter)", "var(--font-ko)", "Pretendard", "Apple SD Gothic Neo", "Malgun Gothic", "Arial", "sans-serif"],
        mono: ["var(--font-jb-mono)", "SFMono-Regular", "Consolas", "monospace"],
      },
      fontSize: {
        "12": ["12px", "1.5"],
        "13": ["13px", "1.5"],
        "14": ["14px", "1.5"],
        "16": ["16px", "1.5"],
        "20": ["20px", "1.5"],
        "24": ["24px", "1.5"],
        "32": ["32px", "1.5"],
      },
      spacing: { sp4: "4px", sp8: "8px", sp12: "12px", sp16: "16px", sp24: "24px", sp32: "32px", sp48: "48px" },
      borderRadius: { r6: "6px", r10: "10px" },
      height: { "ctl-sm": "32px", "ctl-md": "40px" },
      minHeight: { "ctl-sm": "32px", "ctl-md": "40px" },
    },
  },
  plugins: [],
} satisfies Config;
