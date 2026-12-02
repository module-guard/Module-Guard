import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";
// pen.dev Button/{primary,secondary,ghost,danger}/{sm,md}. default·outline 은 기존 호출부 이름이다.
export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-r6 text-14 font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4",
  {
    variants: {
      variant: {
        default: "bg-brand text-white hover:bg-brand-strong",
        primary: "bg-brand text-white hover:bg-brand-strong",
        outline: "border border-line-strong bg-white text-navy hover:bg-canvas",
        secondary: "border border-line-strong bg-white text-navy hover:bg-canvas",
        ghost: "text-brand-text hover:bg-brand-soft",
        danger: "bg-sev-critical text-white hover:bg-sev-critical-fg",
      },
      size: { default: "h-ctl-md px-4", md: "h-ctl-md px-4", sm: "h-ctl-sm px-3 text-13", icon: "h-ctl-md w-ctl-md" },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);
export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement>, VariantProps<typeof buttonVariants> { asChild?: boolean }
export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(({ className, variant, size, asChild = false, ...props }, ref) => { const Comp = asChild ? Slot : "button"; return <Comp className={cn(buttonVariants({ variant, size, className }))} ref={ref} {...props} />; });
Button.displayName = "Button";
