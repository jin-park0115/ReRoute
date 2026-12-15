// 목업(docs/design/reroute-mobile-mockup.html)의 제주 노을·바다·산·등대·비행기 일러스트를 그대로 옮김
const flowers = Array.from({ length: 36 }, (_, i) => ({
  cx: i % 2 ? 350 + ((i * 7) % 43) : (i * 13) % 73,
  cy: 182 + ((i * 11) % 19),
  r: 2 + (i % 3),
}))

export function JejuArt({ className = '' }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 390 200" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs>
        <linearGradient id="rr-sky" x2="0" y2="1"><stop stopColor="#ffe5cb" /><stop offset=".72" stopColor="#ffb48b" /></linearGradient>
        <linearGradient id="rr-sea" x2="0" y2="1"><stop stopColor="#62bcba" /><stop offset="1" stopColor="#117982" /></linearGradient>
      </defs>
      <path fill="url(#rr-sky)" d="M0 0H390V200H0Z" />
      <circle cx="298" cy="90" r="38" fill="#fff2b9" />
      <path fill="#fff7e1" d="M186 63q8-10 19-7q8-18 26-6q12-3 21 13M317 36q9-9 20-7q15-21 33 0l25 7" />
      <path d="M180 90Q250 16 307 25" fill="none" stroke="#ac6144" strokeDasharray="4 5" />
      <path transform="translate(304 24) rotate(-9)" fill="#183e46" d="M-11 0l-5-6h4l6 4h9l-9-14h5L11-2Q23-2 23 0T11 2L-1 16h-5L3 2h-9l-6 4h-4Z" />
      <path fill="#be8780" d="M0 138L66 120L113 132L178 111L208 92L232 90L259 108L330 136H0" />
      <path fill="#566e79" d="M0 120L56 131L118 114L166 122L215 104L250 124L312 139H0" />
      <path fill="url(#rr-sea)" d="M0 136H390V200H0Z" />
      <path stroke="#ffe8ae" strokeWidth="2" d="M267 139h60m-48 5h35m-29 5h19m-37 7h40m-29 8h17m-18 9h10" />
      <path fill="#18545a" d="M390 105l-34 6-16 18-29 8-10 8h89M0 127l60 7 20 10 73 12-40 4-113-2" />
      <path fill="#fff9e5" d="M337 131l4-40h10l4 40Z" />
      <path fill="#dc563d" d="M337 92l9-10 9 10ZM339 100h14v5h-14Z" />
      <path stroke="#193f48" strokeWidth="3" d="M346 93v6m0 22v9" />
      <path stroke="#c1e5db" d="M16 167h55m22 6h60m28-14h30m-49 29h75m-22-41h38m-5 30h18" />
      <path fill="#123f46" d="M0 169l44 9 21-5 34 16 80 11H0M255 200l38-13 18-13 27 1 19-16 33-5v46" />
      <g fill="#ffb447">{flowers.map((f, i) => <circle key={i} {...f} />)}</g>
    </svg>
  )
}
