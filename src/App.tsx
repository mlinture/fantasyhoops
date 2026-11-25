import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import Rankings from './pages/Rankings'
import Movers from './pages/Movers'
import PlayerPage from './pages/PlayerPage'
import Trade from './pages/Trade'
import Team from './pages/Team'
import League from './pages/League'
import Admin from './pages/Health'
import { SettingsProvider } from './lib/settings'
import { PlayerTabsProvider } from './lib/playerTabs'

export default function App() {
  return (
    <SettingsProvider>
      <PlayerTabsProvider>
        <BrowserRouter>
          <Routes>
            <Route element={<Layout />}>
              <Route index element={<Rankings />} />
              <Route path="player/:id" element={<PlayerPage />} />
              <Route path="movers" element={<Movers />} />
              <Route path="trade" element={<Trade />} />
              <Route path="team" element={<Team />} />
              <Route path="league" element={<League />} />
              <Route path="admin" element={<Admin />} />
              <Route path="health" element={<Navigate to="/admin" replace />} />
            </Route>
          </Routes>
        </BrowserRouter>
      </PlayerTabsProvider>
    </SettingsProvider>
  )
}
