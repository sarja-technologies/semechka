// The Work browser tests run against the real backend (tests/work2_devserver.py); there is no separate mock any more, so
// this name stays for `npm run e2e:work2` and points at the same configuration.
export { default, PORT } from './playwright.work2-real.config';
