import { Link } from 'react-router-dom'
import documentImage from '../assets/tax-documents.webp'
import Brand from '../components/Brand'
import Icon from '../components/Icon'

const capabilities = [
  ['file', 'Annual Information Statements', 'Browse AIS by financial year.'],
  ['files', 'Filed income tax returns', 'Find returns and files by assessment year.'],
  ['history', 'Audit history', 'See what was fetched, saved, and opened.'],
]

const workflow = [
  ['userPlus', 'Add a customer', 'Use the taxpayer’s PAN and portal credentials to create their record.'],
  ['download', 'Start a fetch', 'Choose AIS or filed returns. Follow the run and answer any verification requests in Needs you.'],
  ['folder', 'Review the results', 'Open the customer’s documents, review available summaries, and download the files.'],
]

export default function LandingPage() {
  return (
    <div className="landing">
      <header className="public-header">
        <div className="public-wrap public-nav">
          <Brand />
          <nav aria-label="Overview">
            <a href="#documents">Documents</a>
            <a href="#how">How it works</a>
          </nav>
          <Link to="/login" className="btn public-signin">Staff sign in <Icon name="arrow" size={16} /></Link>
        </div>
      </header>

      <main>
        <section className="public-wrap hero" aria-labelledby="landing-title">
          <div className="hero-copy">
            <p className="hero-kicker"><span />Tax document workspace</p>
            <h1 id="landing-title">Tax documents,<br /><span>all in one place.</span></h1>
            <p className="hero-lead">Collect Annual Information Statements and filed returns for your customers. Track each fetch and find the files when you need them.</p>
            <div className="hero-actions">
              <Link to="/login" className="btn btn-primary">Open staff console <Icon name="arrow" size={18} /></Link>
              <a className="text-action" href="#how">See how it works <Icon name="chevronDown" size={16} /></a>
            </div>
          </div>

          <div className="hero-image">
            <img src={documentImage} alt="" width="1327" height="1185" fetchPriority="high" />
          </div>
        </section>

        <section className="public-wrap capability-strip" id="documents" aria-label="Available in the workspace">
          {capabilities.map(([icon, title, description]) => (
            <div className="capability" key={title}>
              <span className="feature-icon"><Icon name={icon} size={22} /></span>
              <div><h2>{title}</h2><p>{description}</p></div>
            </div>
          ))}
        </section>

        <section className="how-section" id="how">
          <div className="public-wrap">
            <h2>How a fetch works</h2>
            <ol className="how-grid">
              {workflow.map(([icon, title, description]) => (
                <li className="how-card" key={title}>
                  <span className="feature-icon"><Icon name={icon} size={23} /></span>
                  <h3>{title}</h3>
                  <p>{description}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>
      </main>

      <footer className="public-wrap public-footer">
        <Brand />
        <Link to="/login" className="text-action">Staff sign in <Icon name="arrow" size={16} /></Link>
      </footer>
    </div>
  )
}
