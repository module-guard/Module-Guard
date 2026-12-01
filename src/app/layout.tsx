import type { Metadata } from "next";
import { Inter, JetBrains_Mono, Noto_Sans_KR } from "next/font/google";
import "./globals.css";

// 디자인의 글꼴: 영문 Inter, 한글 Pretendard(없으면 Noto Sans KR), 코드 JetBrains Mono.
// Pretendard 파일을 자체 호스팅하면 globals.css 의 --font-sans 에서 이미 앞에 둔 이름으로 쓰인다.
const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });
const ko = Noto_Sans_KR({ subsets: ["latin"], weight: ["400", "500", "600", "700"], variable: "--font-ko", display: "swap" });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-jb-mono", display: "swap" });

export const metadata: Metadata = {
  title: {
    default: "ModuleGuard | Terraform Module Intelligence",
    template: "%s | ModuleGuard",
  },
  description:
    "Terraform 보안 설정과 공급망 영향 경로를 코드 근거로 분석하는 플랫폼입니다.",
};
export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="ko" className={`${inter.variable} ${ko.variable} ${mono.variable}`}>
      <body>{children}</body>
    </html>
  );
}
