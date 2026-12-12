function App() {
  const columns = [
    { field: 'BillingCountry', headerName: 'מדינה' },
    { field: 'GenreName', headerName: 'ז'אנר' },
    { field: 'Notes', headerName: 'הערות וכו'' },
  ];
  return <SectionCard title="ז'אנרים מובילים"><DataTable columns={columns} pageSize={10} /></SectionCard>;
}
