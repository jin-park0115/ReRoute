import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { GmailPage } from './pages/GmailPage'
import './styles/index.css'

const gmailView = new URLSearchParams(location.search).has('gmail')
createRoot(document.getElementById('root')!).render(<StrictMode>
  {gmailView ? <GmailPage onBack={() => window.location.assign(window.location.pathname)} /> : <App />}
</StrictMode>)
