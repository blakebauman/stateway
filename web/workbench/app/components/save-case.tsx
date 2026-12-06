import { Button } from '@stateway/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogError,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@stateway/ui/dialog';
import { Field, FieldDescription, FieldGroup, FieldLabel } from '@stateway/ui/field';
import { Input } from '@stateway/ui/input';
import { Textarea } from '@stateway/ui/textarea';
import { useId, useState } from 'react';
import { caseBody, caseRefusal, savedCase } from '../lib/authoring.ts';
import type { Service } from '../lib/service.ts';
import type { CaseDraft } from '../lib/transcript.ts';

/**
 * Under `stateway dev`, keep the last run as an eval case. The form starts from what the run
 * did; the author corrects it to what the agent should do, and the service appends it to the
 * app's cases file.
 */
export function SaveCase(props: {
  service: Service;
  draft: CaseDraft;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const { draft } = props;
  const [id, setId] = useState('');
  const [skill, setSkill] = useState('');
  const [expectedTools, setExpectedTools] = useState(draft.expectedTools.join(', '));
  const [expectedDenied, setExpectedDenied] = useState(draft.expectedDenied.join(', '));
  const [answerContains, setAnswerContains] = useState('');
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const ids = { id: useId(), skill: useId(), tools: useId(), denied: useId(), answer: useId() };

  async function save() {
    setBusy(true);
    setProblems([]);
    try {
      const reply = await props.service.post(
        '/v1/dev/app/evals/cases',
        caseBody({
          id,
          agent: draft.agent,
          intent: draft.intent,
          prompt: draft.prompt,
          skill,
          expectedTools,
          expectedDenied,
          answerContains,
        }),
      );
      const saved = savedCase(reply);
      if (saved === undefined) {
        setProblems(caseRefusal(reply));
        return;
      }
      props.onSaved(
        saved.problems.length === 0
          ? `Saved as case ${id.trim()} in ${saved.path}.`
          : `Saved as case ${id.trim()} in ${saved.path}. The check now reports: ${saved.problems.join(' ')}`,
      );
    } catch {
      setProblems(['The service could not be reached.']);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && props.onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Save this run as an eval case</DialogTitle>
          <DialogDescription>
            The case is the message you sent, under intent{' '}
            <span className="font-mono">{draft.intent}</span>, for agent{' '}
            <span className="font-mono">{draft.agent}</span>. The fields below start from what the
            run did. Change them to what the agent should do.
          </DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-6"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor={ids.id}>Case id</FieldLabel>
              <Input
                id={ids.id}
                value={id}
                onChange={(event) => setId(event.target.value)}
                placeholder="reads-the-oncall-page"
                pattern="[a-z0-9]+(-[a-z0-9]+)*"
                maxLength={64}
                required
                spellCheck={false}
              />
              <FieldDescription>Lowercase words joined by hyphens.</FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor={ids.tools}>Tools it should call, in order</FieldLabel>
              <Input
                id={ids.tools}
                value={expectedTools}
                onChange={(event) => setExpectedTools(event.target.value)}
                spellCheck={false}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor={ids.denied}>Calls the policy should deny</FieldLabel>
              <Input
                id={ids.denied}
                value={expectedDenied}
                onChange={(event) => setExpectedDenied(event.target.value)}
                spellCheck={false}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor={ids.answer}>Text the answer should contain</FieldLabel>
              <Textarea
                id={ids.answer}
                rows={2}
                value={answerContains}
                onChange={(event) => setAnswerContains(event.target.value)}
              />
              <FieldDescription>One per line. Case is ignored.</FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor={ids.skill}>Skill it measures</FieldLabel>
              <Input
                id={ids.skill}
                value={skill}
                onChange={(event) => setSkill(event.target.value)}
                spellCheck={false}
              />
              <FieldDescription>
                Optional. Measuring that skill on the Evals page then runs this case.
              </FieldDescription>
            </Field>
          </FieldGroup>
          {draft.hadHistory && (
            <p className="text-muted-foreground text-sm">
              This run followed earlier messages. A case holds one message and no history, so the
              agent may act differently when the case runs.
            </p>
          )}
          {problems.length > 0 && (
            <DialogError title="The case was not saved">
              <ul className="list-disc pl-4">
                {problems.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </DialogError>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={props.onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || id.trim() === ''}>
              Save case
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
