import { useEffect } from "react";
import { Routes, Route } from "react-router-dom";
import { useStore } from "./store";
import TopBar from "./components/TopBar.jsx";
import Overview from "./pages/Overview.jsx";
import SlopeDetail from "./pages/SlopeDetail.jsx";
import Login from "./pages/Login.jsx";
import PanduanPenggunaan from "./pages/PanduanPenggunaan.jsx";
import AdminSites from "./pages/AdminSites.jsx";
import Devices from "./pages/Devices.jsx";
import Settings from "./pages/Settings.jsx";
import AuditLogPage from "./pages/AuditLogPage.jsx";
import Sites from "./pages/Sites.jsx";
import Users from "./pages/Users.jsx";
import Uploads from "./pages/Uploads.jsx";
import MFAEnroll from "./pages/MFAEnroll.jsx";
import PPK from "./pages/PPK.jsx";
import BaseReferences from "./pages/BaseReferences.jsx";
import BlastControl from "./pages/BlastControl.jsx";
import SensorMonitoring from "./pages/SensorMonitoring.jsx";
import EnvironmentalMonitoring from "./pages/EnvironmentalMonitoring.jsx";
import SensorManagement from "./pages/SensorManagement.jsx";
import RequireAuth from "./context/RequireAuth.jsx";
import { useAuth } from "./context/AuthContext.jsx";
function AuthenticatedApp() {
  const connect = useStore((s) => s.connect);
  const disconnect = useStore((s) => s.disconnect);
  const { authFetch } = useAuth();
  useEffect(() => {
    connect(authFetch);
    return () => disconnect();
  }, [connect, disconnect, authFetch]);
  return (
    <div className="app">
      <div className="stage">
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/sites/:id" element={<SlopeDetail />} />
          <Route path="/panduan" element={<PanduanPenggunaan />} />
          <Route path="/admin/sites" element={<AdminSites />} />
          <Route path="/devices" element={<Devices />} />
          <Route path="/sites" element={<Sites />} />
          <Route path="/users" element={<Users />} />
          <Route path="/mfa/enroll" element={<MFAEnroll />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/settings/sensors" element={<SensorManagement />} />
          <Route path="/audit-log" element={<AuditLogPage />} />
          <Route path="/uploads" element={<Uploads />} />
          <Route path="/ppk" element={<PPK />} />
          <Route path="/base-references" element={<BaseReferences />} />
            <Route path="/blast" element={<BlastControl />} />
            <Route path="/sensors" element={<SensorMonitoring />} />
            <Route path="/weather" element={<EnvironmentalMonitoring />} />
            <Route path="/weather/:metricSlug" element={<EnvironmentalMonitoring />} />
        </Routes>
      </div>
      <TopBar />
    </div>
  );
}
export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<RequireAuth minRole="viewer" />}>
        <Route path="/*" element={<AuthenticatedApp />} />
      </Route>
    </Routes>
  );
}
