import TopBar from "../../components/TopBar";
import Hub from "../../components/Hub";

export const metadata = {
  title: "FailLens Hub — community fixes for Portaldot errors",
  description: "Post a stuck Portaldot tx with a POT bounty, answer others, and share, upvote and tip error fixes on-chain.",
};

export default function HubPage() {
  return (
    <>
      <TopBar status="Portaldot V3 · FailLens Hub" />
      <main className="wrap-wide">
        <section className="d-hero">
          <div className="kicker">Built on pdk · FailLens</div>
          <h1>Stuck on a Portaldot error? Ask, answer, get paid.</h1>
          <p className="d-lede">
            pdk decodes a failed transaction into a fix. When it can&apos;t, post the tx here with a POT bounty and
            the community answers. Good fixes get upvoted and tipped, and the best ones flow back into pdk&apos;s
            knowledge base. Decode first in the <a href="/dashboard">dashboard</a>.
          </p>
        </section>
        <Hub />
      </main>
    </>
  );
}
