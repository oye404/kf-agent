export function articleHeadingId(title: string, index: number) {
  const normalized = title.trim().toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "-").replace(/^-|-$/g, "")
  return `section-${index + 1}-${normalized || "heading"}`
}
