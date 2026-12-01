import Link from "next/link";
import { Search } from "lucide-react";
import { buttonVariants } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
export default function NotFound() {
  return (
    <div className="mx-auto max-w-xl py-12">
      <h1 className="sr-only">페이지를 찾을 수 없습니다</h1>
      <EmptyState
        title="페이지를 찾을 수 없습니다"
        desc="주소가 바뀌었거나 없는 페이지입니다."
        action={
          <Link href="/explore" className={buttonVariants()}>
            <Search aria-hidden /> 모듈 탐색
          </Link>
        }
      />
    </div>
  );
}
