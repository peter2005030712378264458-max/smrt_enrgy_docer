import config from './playwright.config.js'
export default { ...config, webServer: undefined, use: {baseURL:'https://127.0.0.1:15443', ignoreHTTPSErrors:true, trace:'off'} }
