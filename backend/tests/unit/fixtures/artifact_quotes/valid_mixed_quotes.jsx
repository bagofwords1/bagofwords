function App() {
  const label = 'סה"כ';
  const note = "don't";
  const escaped = 'ז\'אנר';
  return <SectionCard title="ז'אנרים מובילים" subtitle={`${label} ${note} ${escaped}`} />;
}
