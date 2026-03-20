import { BrowserRouter, Routes, Route } from "react-router-dom";
import { Dashboard } from "@/pages/Dashboard";
import { JobDetail } from "@/pages/JobDetail";

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/job/:requestId" element={<JobDetail />} />
      </Routes>
    </BrowserRouter>
  );
}
