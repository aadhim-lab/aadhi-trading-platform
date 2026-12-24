import type { Metadata } from "next";
import { EvaluationScreen } from "@/features/evaluations";

export const metadata: Metadata = { title: "Final check" };

export default async function Page({ params }: { params: Promise<{ evaluationId: string }> }) {
  const { evaluationId } = await params;
  return <EvaluationScreen evaluationId={evaluationId} />;
}
