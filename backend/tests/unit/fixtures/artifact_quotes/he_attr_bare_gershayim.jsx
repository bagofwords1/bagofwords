function App() {
  return (
    <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
      <KPICard title="סה"כ הכנסות" value={fmt(1, { currency: true })} />
      <KPICard title="סה"כ לקוחות" value={fmt(2)} />
    </div>
  );
}
