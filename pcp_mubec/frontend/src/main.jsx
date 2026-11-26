import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App.jsx';
import './App.css';

// O PCP pode rodar na raiz do site ou montado dentro do FlowLog (em /pcp/).
// Todas as chamadas do app usam caminhos absolutos ("/api/..."), então aqui
// eles ganham o prefixo da pasta de onde a página foi servida.
const BASE = window.location.pathname.replace(/\/[^/]*$/, '');
if (BASE) {
  const fetchOriginal = window.fetch.bind(window);
  window.fetch = (input, init) => fetchOriginal(
    typeof input === 'string' && input.startsWith('/') && !input.startsWith('//') ? BASE + input : input,
    init,
  );
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
