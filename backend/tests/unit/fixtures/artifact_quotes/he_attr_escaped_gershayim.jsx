function App() {
  const totalRevenue = 2328.6;
  return (
    <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
      <KPICard 
        title="סה\"כ הכנסות" 
        value={fmt(totalRevenue, { currency: true })} 
        variant="accent" 
      />
    </div>
  );
}
