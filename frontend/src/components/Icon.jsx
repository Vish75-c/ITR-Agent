const paths = {
  activity: 'M3 12h4l3-7 4 14 3-7h4',
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  back: 'M20 12H5m6-6-6 6 6 6',
  check: 'm5 12 4 4L19 6',
  circleCheck: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM8 12l3 3 5-6',
  close: 'm6 6 12 12M18 6 6 18',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 7v5l3 2',
  chevron: 'm9 18 6-6-6-6',
  chevronDown: 'm6 9 6 6 6-6',
  download: 'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  external: 'M13 5h6v6m0-6-8 8m6 0v6H5V7h6',
  eye: 'M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12Zm12.5 0a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Z',
  eyeOff: 'm3 3 18 18M10.7 6.1 12 6c6.4 0 10 6 10 6s-1.3 2.2-3.8 3.9M6.1 6.9C3.5 8.6 2 12 2 12s3.6 6 10 6c1.4 0 2.7-.3 3.9-.8M9.8 10.8a2.5 2.5 0 0 0 3.4 3.4',
  file: 'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6',
  files: 'M8 6h8l4 4v11H8zM16 6v5h4M16 3H4v14',
  folder: 'M3 7h7l2 2h9v11H3zM3 7V5h7l2 2h7v2',
  history: 'M5 7a9 9 0 1 1-1.7 7M5 3v4H1m11 0v5l3 2',
  inbox: 'M4 4h16l2 10v6H2v-6L4 4ZM3 14h5l1 2h6l1-2h5',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
  menu: 'M4 6h16M4 12h16M4 18h16',
  userPlus: 'M4 20v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2M14 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM20 8v6m-3-3h6',
  plus: 'M12 5v14M5 12h14',
  search: 'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-1.7 4.3 5.2 5.2',
  shield: 'M12 3l8 3v5c0 5-3 8-8 10-5-2-8-5-8-10V6l8-3Zm-3 9 2 2 4-4',
  signout: 'M15 17l5-5-5-5m5 5H9m1 8H4V4h6',
  users: 'M4 20v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2m4 0v-2a4 4 0 0 0-3-3.9M14 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Zm2-4a4 4 0 0 1 0 8',
  warning: 'M10.3 4.9 2.7 18a1.4 1.4 0 0 0 1.2 2h16.2a1.4 1.4 0 0 0 1.2-2L13.7 4.9a2 2 0 0 0-3.4 0ZM12 9v4m0 3h.01',
}

export default function Icon({ name, size = 20, className }) {
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none"
         stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
         aria-hidden="true" focusable="false">
      <path d={paths[name]} />
    </svg>
  )
}
