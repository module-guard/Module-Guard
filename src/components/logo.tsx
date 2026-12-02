import Image from "next/image";
export function Logo({
  small = false,
  dark = false,
  nav = false,
}: {
  small?: boolean;
  dark?: boolean;
  nav?: boolean;
}) {
  return (
    <div className="flex items-center gap-2.5">
      <Image
        src={dark ? "/brand/mark-on-dark.png" : "/brand/mark.png"}
        alt=""
        width={nav ? 24 : 32}
        height={nav ? 24 : 32}
        priority
      />
      {!small && (
        <span className={nav ? "text-16 font-bold text-navy" : "text-[21px] font-bold tracking-[-.8px]"}>
          ModuleGuard<span className="text-brand-text">.</span>
        </span>
      )}
    </div>
  );
}
