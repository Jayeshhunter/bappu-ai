import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import App from './App';
import Overlay from './Overlay';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {new URLSearchParams(window.location.search).get('overlay') === '1' ? <Overlay /> : <App />}
  </StrictMode>
);
