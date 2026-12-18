/* Consistent outline icons; no external fonts or image requests. */
const paths={
 dashboard:<><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></>,
 patients:<><circle cx="9" cy="7" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3M19 7v6m-3-3h6"/></>,
 billing:<><path d="M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h7"/></>,
 payments:<><rect x="2" y="5" width="20" height="14" rx="3"/><path d="M2 10h20M6 15h3"/></>,
 finance:<><path d="M3 10h18L12 3 3 10zm2 10h14M3 23h18M6 10v10m6-10v10m6-10v10"/></>,
 administration:<><path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6z"/><path d="M12 8v8m-4-4h8"/></>,
 reports:<><path d="M4 3h12l4 4v14H4zM15 3v5h5M8 17v-3m4 3v-6m4 6v-4"/></>,
 addPatient:<><circle cx="9" cy="7" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3m4-7v6m-3-3h6"/></>,
 verify:<><path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6zM8 12l3 3 5-6"/></>,
 print:<><path d="M6 9V3h12v6M6 18H3v-8h18v8h-3M6 14h12v7H6zM17 11h1"/></>,
 chevron:<path d="m9 5 7 7-7 7"/>,
 menu:<path d="M3 6h18M3 12h18M3 18h18"/>
};
export default function SidebarIcon({name,className=''}){
 return <svg className={`sidebar-svg-icon ${className}`} width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">{paths[name]||paths.billing}</svg>;
}
