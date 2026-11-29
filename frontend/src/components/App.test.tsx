import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "../lib/api";
import { App } from "./App";

vi.mock("../lib/api");
vi.mock("./Labeler", () => ({
  Labeler: ({ project, onExit }: { project: { name: string }; onExit: () => void }) => (
    <div>
      <p>labeling {project.name}</p>
      <button type="button" onClick={onExit}>
        exit
      </button>
    </div>
  ),
}));
const a = vi.mocked(api);

async function logIn(user: ReturnType<typeof userEvent.setup>, register = false) {
  if (register) await user.click(screen.getByRole("button", { name: "Create an account" }));
  await user.type(screen.getByLabelText("Email"), "me@x.co");
  await user.type(screen.getByLabelText("Password"), "password1");
  await user.click(screen.getByRole("button", { name: register ? "Create Account" : "Log In" }));
}

describe("App", () => {
  it("logs in and lists the projects", async () => {
    a.login.mockResolvedValue();
    a.projects.mockResolvedValue([
      { id: 1, name: "Pets" },
      { id: 2, name: "Cars" },
    ]);
    const user = userEvent.setup();
    render(<App />);
    expect(screen.getByRole("heading", { name: "Log In to Freeflow" })).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await logIn(user);
    expect(a.login).toHaveBeenCalledWith("me@x.co", "password1");
    expect(a.register).not.toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: "Pets" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cars" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the error when logging in fails and stays on the form", async () => {
    a.login.mockRejectedValue(new Error('401 {"detail":"bad credentials"}'));
    const user = userEvent.setup();
    render(<App />);
    await logIn(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Email or password is incorrect");
    expect(a.projects).not.toHaveBeenCalled();
  });

  it("registers and then logs in", async () => {
    a.register.mockResolvedValue({ id: 1, email: "me@x.co" });
    a.login.mockResolvedValue();
    a.projects.mockResolvedValue([]);
    const user = userEvent.setup();
    render(<App />);
    await logIn(user, true);
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
    expect(a.register).toHaveBeenCalledWith("me@x.co", "password1");
    expect(a.login).toHaveBeenCalledWith("me@x.co", "password1");
  });

  it("does not log in when registration fails", async () => {
    a.register.mockRejectedValue(new Error("409 exists"));
    const user = userEvent.setup();
    render(<App />);
    await logIn(user, true);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "An account with this email already exists",
    );
    expect(a.login).not.toHaveBeenCalled();
  });

  it("creates a project, clears the input and loads the list only once", async () => {
    a.login.mockResolvedValue();
    a.projects.mockResolvedValue([]);
    a.createProject.mockResolvedValue({ id: 5, name: "Birds" });
    const user = userEvent.setup();
    render(<App />);
    await logIn(user);
    await user.type(await screen.findByLabelText("new project"), "Birds");
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("button", { name: "Birds" })).toBeInTheDocument();
    expect(a.createProject).toHaveBeenCalledWith("Birds");
    expect(screen.getByLabelText("new project")).toHaveValue("");
    expect(a.projects).toHaveBeenCalledTimes(1);
  });

  it("shows project creation errors", async () => {
    a.login.mockResolvedValue();
    a.projects.mockResolvedValue([]);
    a.createProject.mockRejectedValue(new Error("422 name"));
    const user = userEvent.setup();
    render(<App />);
    await logIn(user);
    await user.type(await screen.findByLabelText("new project"), "x");
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("422 name");
    expect(screen.getByLabelText("new project")).toHaveValue("x");
  });

  it("shows a loading state and then the error when the project list fails", async () => {
    a.login.mockResolvedValue();
    a.projects.mockRejectedValue(new Error("500 boom"));
    const user = userEvent.setup();
    render(<App />);
    await logIn(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("500 boom");
  });

  it("shows Loading… while the project list is pending", async () => {
    a.login.mockResolvedValue();
    a.projects.mockReturnValue(new Promise(() => undefined));
    const user = userEvent.setup();
    render(<App />);
    await logIn(user);
    expect(await screen.findByText("Loading…")).toBeInTheDocument();
  });

  it("opens a project in the labeler and returns to the list on exit", async () => {
    a.login.mockResolvedValue();
    a.projects.mockResolvedValue([{ id: 1, name: "Pets" }]);
    const user = userEvent.setup();
    render(<App />);
    await logIn(user);
    await user.click(await screen.findByRole("button", { name: "Pets" }));
    expect(screen.getByText("labeling Pets")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "exit" }));
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
  });
});
