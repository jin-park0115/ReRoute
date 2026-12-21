import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { AccountGate, startAccount } from './pages/AccountPage'
import './styles/index.css'

const boot = startAccount()
createRoot(document.getElementById('root')!).render(<StrictMode>
  <AccountGate boot={boot}><App /></AccountGate>
</StrictMode>)
