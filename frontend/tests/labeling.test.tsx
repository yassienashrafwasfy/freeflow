import { describeFeature, loadFeature } from "@amiceli/vitest-cucumber";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "../src/components/App";
import { SCALE, installCanvas, installImage } from "../src/test/canvas";
import { addImage, addProject, resetServer, server } from "./fakeApi";

vi.mock("../src/lib/api", async () => {
  const { fakeApi: api } = await import("./fakeApi");
  return { api, setToken: () => undefined };
});

const feature = await loadFeature("tests/features/labeling.feature");
const ctx = installCanvas();
installImage();
const user = userEvent.setup();

const canvas = () => screen.getByLabelText("canvas");
const at = (x: number, y: number) => ({ clientX: x * SCALE, clientY: y * SCALE });

async function logIn(email: string, password: string) {
  await user.type(screen.getByLabelText("email"), email);
  await user.type(screen.getByLabelText("password"), password);
  await user.click(screen.getByRole("button", { name: "Log in" }));
}

describeFeature(feature, ({ AfterEachScenario, Background, Scenario }) => {
  // Background runs before each scenario's own hooks, so reset *after* a scenario.
  AfterEachScenario(() => {
    cleanup();
    resetServer();
    vi.clearAllMocks();
  });

  Background(({ Given, And }) => {
    Given(
      "the server knows the user {string} with password {string}",
      (_c, e: string, p: string) => {
        server.users.set(e, p);
      },
    );
    And(
      "the server has a project {string} with the classes {string}",
      (_c, name: string, cs: string) => {
        addProject(name, cs.split(", "));
      },
    );
    And(
      "the project has an image {string} of {int}x{int}",
      (_c, f: string, w: number, h: number) => {
        addImage(1, f, w, h);
      },
    );
  });

  const openApp = () => {
    render(<App />);
  };
  const loggedIn = async () => {
    openApp();
    await logIn("ann@x.co", "password1");
  };
  const openPets = async () => {
    await user.click(await screen.findByRole("button", { name: "Pets" }));
    await waitFor(() => {
      expect(ctx.drawImage).toHaveBeenCalled();
    });
  };

  Scenario("Logging in lists my projects", ({ Given, When, Then }) => {
    Given("I open the app", openApp);
    When("I log in as {string} with password {string}", (_c, e: string, p: string) => logIn(e, p));
    Then("I see the project {string}", async (_c, name: string) => {
      expect(await screen.findByRole("button", { name })).toBeInTheDocument();
    });
  });

  Scenario("A wrong password shows an error", ({ Given, When, Then }) => {
    Given("I open the app", openApp);
    When("I log in as {string} with password {string}", (_c, e: string, p: string) => logIn(e, p));
    Then("I see the error {string}", async (_c, text: string) => {
      expect(await screen.findByRole("alert")).toHaveTextContent(text);
    });
  });

  Scenario("Creating a project", ({ Given, When, Then }) => {
    Given("I am logged in", loggedIn);
    When("I create the project {string}", async (_c, name: string) => {
      await user.type(await screen.findByLabelText("new project"), name);
      await user.click(screen.getByRole("button", { name: "Create" }));
    });
    Then("I see the project {string}", async (_c, name: string) => {
      expect(await screen.findByRole("button", { name })).toBeInTheDocument();
    });
  });

  Scenario("Adding a class gives it the next hotkey", ({ Given, And, When, Then }) => {
    Given("I am logged in", loggedIn);
    And("I opened the project {string}", openPets);
    When("I add the class {string}", async (_c, name: string) => {
      await user.type(screen.getByLabelText("new class"), name);
      await user.click(screen.getByRole("button", { name: "+" }));
    });
    Then("I see the class {string}", async (_c, label: string) => {
      expect(await screen.findByRole("button", { name: label })).toBeInTheDocument();
    });
  });

  const uploadFiles = async (files: File[]) => {
    await user.upload(screen.getByLabelText("upload"), files);
  };
  const imageListShows = async (names: string) => {
    for (const name of names.split(", ")) {
      expect(await screen.findByRole("button", { name: new RegExp(name) })).toBeInTheDocument();
    }
  };
  const uploadListSays = async (name: string, verdict: string) => {
    await waitFor(() => {
      const row = screen.getByText(name, { selector: ".bulk-name" }).closest("li");
      expect(row).toHaveTextContent(verdict);
    });
  };

  Scenario("Uploading an image", ({ Given, And, When, Then }) => {
    Given("I am logged in", loggedIn);
    And("I opened the project {string}", openPets);
    When("I upload the image {string}", (_c, name: string) =>
      uploadFiles([new File(["x"], name, { type: "image/png" })]),
    );
    Then("the image list shows {string}", (_c, name: string) => imageListShows(name));
  });

  Scenario("Uploading several images shows a result for each", ({ Given, And, When, Then }) => {
    Given("I am logged in", loggedIn);
    And("I opened the project {string}", openPets);
    When("I upload the images {string}", (_c, names: string) =>
      uploadFiles(names.split(", ").map((n) => new File(["x"], n, { type: "image/png" }))),
    );
    Then("the image list shows {string}", (_c, names: string) => imageListShows(names));
    And(
      "the upload list says all of {string} are {string}",
      async (_c, names: string, v: string) => {
        for (const n of names.split(", ")) await uploadListSays(n, v);
      },
    );
  });

  Scenario(
    "An image that is already in the project is reported as skipped",
    ({ Given, And, When, Then }) => {
      Given("I am logged in", loggedIn);
      And("I opened the project {string}", openPets);
      When("I upload the image {string}", (_c, name: string) =>
        uploadFiles([new File(["x"], name, { type: "image/png" })]),
      );
      Then("the upload list says {string} is {string}", (_c, n: string, v: string) =>
        uploadListSays(n, v),
      );
      And("the image list has {int} entry named {string}", (_c, count: number, name: string) => {
        const entries = screen
          .getAllByRole("button")
          .filter((b) => b.className.includes("thumb") && b.textContent.includes(name));
        expect(entries).toHaveLength(count);
      });
    },
  );

  Scenario(
    "A file that is not an image is refused before anything is sent",
    ({ Given, And, When, Then }) => {
      Given("I am logged in", loggedIn);
      And("I opened the project {string}", openPets);
      When("I upload the file {string} of type {string}", (_c, name: string, type: string) => {
        // userEvent would drop it because of the input's accept filter, as a browser dialog would
        fireEvent.change(screen.getByLabelText("upload"), {
          target: { files: [new File(["x"], name, { type })] },
        });
      });
      Then("the upload list says {string} is {string}", (_c, n: string, v: string) =>
        uploadListSays(n, v),
      );
      And("the upload list shows the error {string}", async (_c, text: string) => {
        expect(await screen.findByText(text)).toBeInTheDocument();
      });
    },
  );

  Scenario("The image list shows thumbnails", ({ Given, And, Then }) => {
    Given("I am logged in", loggedIn);
    And("I opened the project {string}", openPets);
    Then("the image list shows a thumbnail for {string}", (_c, name: string) => {
      const button = screen.getByRole("button", { name: new RegExp(name) });
      expect(button.querySelector("img")).toHaveAttribute(
        "src",
        expect.stringContaining("/thumbs/"),
      );
    });
  });

  Scenario("Drawing a box with a class hotkey is autosaved", ({ Given, And, When, Then }) => {
    Given("I am logged in", loggedIn);
    And("I opened the project {string}", openPets);
    When("I press the key {string}", (_c, k: string) => {
      fireEvent.keyDown(window, { key: k });
    });
    And(
      "I draw a box from {int},{int} to {int},{int}",
      (_c, x1: number, y1: number, x2: number, y2: number) => {
        fireEvent.mouseDown(canvas(), at(x1, y1));
        fireEvent.mouseMove(canvas(), at(x2, y2));
        fireEvent.mouseUp(canvas());
      },
    );
    Then(
      "the image {string} is saved with a {string} box at {int},{int} sized {int}x{int}",
      async (_c, file: string, cls: string, x: number, y: number, w: number, h: number) => {
        const image = server.images.get(1)?.find((i) => i.filename === file);
        const klass = server.classes.get(1)?.find((c) => c.name === cls);
        await waitFor(() => {
          expect(server.saved.get(image?.id ?? -1)).toEqual([{ class_id: klass?.id, x, y, w, h }]);
        });
      },
    );
  });

  Scenario("Export links are offered for every format", ({ Given, And, Then }) => {
    Given("I am logged in", loggedIn);
    And("I opened the project {string}", openPets);
    Then("I see the export links {string}", (_c, formats: string) => {
      for (const f of formats.split(", ")) {
        expect(screen.getByRole("link", { name: f })).toHaveAttribute(
          "href",
          `/api/projects/1/export?format=${f}`,
        );
      }
    });
  });
});
