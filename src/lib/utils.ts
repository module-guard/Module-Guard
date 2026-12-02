import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";
// text-12…text-32 는 글자 크기다. 기본 설정은 색으로 오인해 text-white 같은 색 클래스를 지운다.
const twMerge = extendTailwindMerge({
  extend: { classGroups: { "font-size": [{ text: ["12", "13", "14", "16", "20", "24", "32"] }] } },
});
export function cn(...inputs: ClassValue[]) { return twMerge(clsx(inputs)); }
