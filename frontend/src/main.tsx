import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { GmailPage } from './pages/GmailPage'
import './styles/index.css'

const Page = new URLSearchParams(location.search).has('gmail') ? GmailPage : App
createRoot(document.getElementById('root')!).render(<StrictMode><Page /></StrictMode>)
