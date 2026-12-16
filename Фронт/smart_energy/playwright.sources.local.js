import config from './playwright.config.js'
const baseURL = process.env.TEST_WORKSTATION === '1' ? 'https://127.0.0.1:8443' : 'https://127.0.0.1:15443'
export default { ...config, webServer: undefined, use: {baseURL, ignoreHTTPSErrors:true, trace:'off'} }
