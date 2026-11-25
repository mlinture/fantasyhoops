/** Fantasy points as scored: halves and quarters stay exact; only floating-point noise past 2 decimals goes. */
export const fmtFp = (v: number) => (Math.round(v * 100) / 100).toLocaleString(undefined, { maximumFractionDigits: 2 })
export const fmtFpSigned = (v: number) => `${v >= 0 ? '+' : '−'}${fmtFp(Math.abs(v))}`
